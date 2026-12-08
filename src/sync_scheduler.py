import os
import re
import json
import datetime
import pandas as pd
import backoff
from googleapiclient.errors import HttpError
from jsonc_parser.parser import JsoncParser
from utils_calendar_general import get_google_services, create_calendar_event

# --- Configuration ---
SPREADSHEET_ID = '10Z993MrZHH0Da_pXEFZoo0MBdxKhf619fZSuuvaAdlQ'
SIGNUP_SHEET = 'Signup'
CONTACT_SHEET = 'Teacher Contact'
CALENDAR_ID = 'b45a2d5121fed950d815cfa167dd4b3a6aa74c5d62fea928702e6f4300d96545@group.calendar.google.com'  # Replace with specific calendar ID if needed
TEMPLATE_FILE = '_calendar_event_template.jsonc'
CREATED_EVENTS_CSV = 'logs/created_events.csv'
SCOPES = ['https://www.googleapis.com/auth/spreadsheets.readonly', 
          'https://www.googleapis.com/auth/calendar.events']

# Credentials Paths
TOKEN_PATH = '.credentials/token.json'
CREDS_PATH = '.credentials/credentials.json'

# --- Helper Functions ---

def get_services():
    return get_google_services(TOKEN_PATH, CREDS_PATH, SCOPES)

def parse_timezone(tz_str):
    """Extracts a UTC offset string from a timezone dropdown value.

    Args:
        tz_str: Timezone string such as 'EST (UTC-05:00)' or 'GMT (UTC+00:00)'.

    Returns:
        The UTC offset string (e.g., '-05:00'), or None if not matched.
    """
    if not tz_str:
        return None
    match = re.search(r'[A-Z]{3,4}\s\(UTC([+-]\d{2}:\d{2})\)', str(tz_str))
    return match.group(1) if match else None


def _to_24h_12hr(time_str, meridiem):
    """Converts a 12-hour time string and meridiem to 'HH:MM' 24-hour format.

    Args:
        time_str: Time string such as '7' or '7:45'.
        meridiem: 'am' or 'pm' (case-insensitive).

    Returns:
        Formatted 24-hour time string 'HH:MM'.
    """
    parts = time_str.split(':')
    hour = int(parts[0])
    minute = int(parts[1]) if len(parts) > 1 else 0
    mer = meridiem.lower()
    if mer == 'pm' and hour != 12:
        hour += 12
    elif mer == 'am' and hour == 12:
        hour = 0
    return f'{hour:02d}:{minute:02d}'


def _normalize_24h(time_str):
    """Normalizes a 24-hour time string ('0700' or '07:00') to 'HH:MM'.

    Args:
        time_str: 24-hour time string.

    Returns:
        Normalized 'HH:MM' string, or None if out of valid 24-hour range.
    """
    digits = time_str.replace(':', '')
    hour = int(digits[:2])
    minute = int(digits[2:])
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return f'{hour:02d}:{minute:02d}'
    return None


def _infer_start_meridiem(start_str, end_str, end_meridiem):
    """Infers the start meridiem when only the end time specifies am/pm.

    Args:
        start_str: Start time string without meridiem (e.g., '7' or '11:30').
        end_str: End time string (e.g., '7:45' or '12:15').
        end_meridiem: End meridiem ('am' or 'pm').

    Returns:
        Inferred meridiem ('am' or 'pm') for the start time.
    """
    start_h = int(start_str.split(':')[0])
    end_h = int(end_str.split(':')[0])
    end_mer = end_meridiem.lower()
    opposite = 'am' if end_mer == 'pm' else 'pm'

    if end_h == 12 and start_h < 12:
        return opposite
    if start_h > end_h and start_h != 12:
        return opposite
    return end_mer


def parse_time_slot(header_str):
    """Extracts start/end times and duration from a signup column header.

    Supports 24-hour ranges (e.g., '0700 - 0745', '07:00 - 07:45'),
    conventional 12-hour ranges (e.g., '7 - 7:45 am', '7 am - 7:45 am'),
    and single-time fallbacks (defaulting to a 10-minute duration).

    Args:
        header_str: Column header string from the Signup sheet.

    Returns:
        Tuple of (start_iso, end_iso, duration_mins), or (None, None, None)
        if no valid time is found.
    """
    if not header_str:
        return None, None, None

    # 1. Conventional 12-hour range: e.g. '7 - 7:45 am' or '7 am - 7:45 am'
    range_12h = re.search(
        r'(\d{1,2}(?::\d{2})?)\s*([ap]m)?\s*-\s*'
        r'(\d{1,2}(?::\d{2})?)\s*([ap]m)\b',
        header_str,
        re.IGNORECASE,
    )
    if range_12h:
        s_str, s_mer, e_str, e_mer = range_12h.groups()
        if not s_mer:
            s_mer = _infer_start_meridiem(s_str, e_str, e_mer)
        start_iso = _to_24h_12hr(s_str, s_mer)
        end_iso = _to_24h_12hr(e_str, e_mer)
    else:
        # 2. 24-hour range: e.g. '0700 - 0745' or '07:00 - 07:45'
        range_24h = re.search(
            r'\b(\d{2}:?\d{2})\s*-\s*(\d{2}:?\d{2})\b',
            header_str,
        )
        if range_24h:
            start_iso = _normalize_24h(range_24h.group(1))
            end_iso = _normalize_24h(range_24h.group(2))
            if not start_iso or not end_iso:
                return None, None, None
        else:
            # 3. Single-time fallback (12-hour, then 24-hour), default 10 mins
            single_12h = re.search(
                r'(\d{1,2}(?::\d{2})?)\s*([ap]m)\b',
                header_str,
                re.IGNORECASE,
            )
            if single_12h:
                start_iso = _to_24h_12hr(
                    single_12h.group(1), single_12h.group(2)
                )
            else:
                single_24h = re.search(r'\b(\d{2}:?\d{2})\b', header_str)
                if not single_24h:
                    return None, None, None
                start_iso = _normalize_24h(single_24h.group(1))
                if not start_iso:
                    return None, None, None

            start_dt = datetime.datetime.strptime(start_iso, '%H:%M')
            end_dt = start_dt + datetime.timedelta(minutes=10)
            return start_iso, end_dt.strftime('%H:%M'), 10

    start_dt = datetime.datetime.strptime(start_iso, '%H:%M')
    end_dt = datetime.datetime.strptime(end_iso, '%H:%M')
    if end_dt <= start_dt:
        end_dt += datetime.timedelta(days=1)

    duration = int((end_dt - start_dt).total_seconds() / 60)
    return start_iso, end_iso, duration


def parse_time_est(header_str):
    """Deprecated alias for parse_time_slot."""
    return parse_time_slot(header_str)

def col_to_letter(n):
    string = ""
    while n > 0:
        n, remainder = divmod(n - 1, 26)
        string = chr(65 + remainder) + string
    return string

def validate_template(template_path):
    try:
        JsoncParser.parse_file(template_path)
        with open(template_path, 'r') as f:
            return f.read()
    except Exception as e:
        print(f"\nCRITICAL ERROR: {TEMPLATE_FILE} is not valid JSONC.")
        print(f"Details: {str(e)}")
        raise SystemExit(1)

def create_scheduled_events(calendar_service, calendar_id, events_to_create, csv_path):
    """
    Creates a batch of events and logs them to a CSV file.
    Breaks on the first failure and prints the offending event body.
    """
    created_records = []
    for ev in events_to_create:
        try:
            created_event = calendar_service.events().insert(calendarId=calendar_id, body=ev).execute()
            print(f"Created event: {created_event.get('htmlLink')}")
            created_records.append({
                'Summary': created_event.get('summary'),
                'ID': created_event.get('id'),
                'Begin': created_event['start'].get('dateTime') or created_event['start'].get('date')
            })
            
            # Incremental save
            new_row = pd.DataFrame([created_records[-1]])
            if os.path.exists(csv_path):
                new_row.to_csv(csv_path, mode='a', header=False, index=False)
            else:
                new_row.to_csv(csv_path, index=False)
                
        except HttpError as error:
            print(f"An error occurred: {error}")
            print(f"Offending Event Body:\n{json.dumps(ev, indent=2)}")
            print("Stopping execution due to API failure.")
            break
        except Exception as e:
            print(f"An unexpected error occurred: {e}")
            print(f"Offending Event Body:\n{json.dumps(ev, indent=2)}")
            print("Stopping execution due to unexpected failure.")
            break
            
    return created_records

def prepare_event_body(row, template_text):
    """Prepares the event JSON body by substituting variables into the template.

    Args:
        row: Mapping with Date, Day, Start, End, Duration, Contact, and
            optional TimezoneOffset.
        template_text: Raw JSONC template string.

    Returns:
        Parsed event body dictionary ready for Google Calendar API.
    """
    vars_dict = {
        "date": row['Date'],
        "day_of_week": row['Day'],
        "time_iso": row['Start'],
        "end_time_iso": row['End'],
        "duration": row['Duration'],
        "tz_offset": row.get('TimezoneOffset', '-05:00'),
    }
    vars_dict.update(row['Contact'])

    event_json_str = template_text
    for key, val in vars_dict.items():
        # Strip surrounding quotes from json.dumps so newlines/quotes are escaped
        safe_val = json.dumps(str(val))[1:-1]
        event_json_str = event_json_str.replace(f"{{{key}}}", safe_val)

    return JsoncParser.parse_str(event_json_str)

def create_event(service, calendar_id, event_body):
    """
    Inserts an event into the Google Calendar using the shared utility.
    """
    return create_calendar_event(service, calendar_id, event_body)

def main(dry_run=True, test_teacher=None, limit=None):
    if dry_run:
        print("\n[DRY RUN MODE] Use --run to actually create events.")
    
    sheets_service, calendar_service = get_services()

    # 0. Validate Template early
    template_str = validate_template(TEMPLATE_FILE)
    
    # 1. Fetch Contact Data
    contact_range = f"'{CONTACT_SHEET}'!A1:F100"
    contact_result = sheets_service.spreadsheets().values().get(
        spreadsheetId=SPREADSHEET_ID, range=contact_range).execute()
    contact_rows = contact_result.get('values', [])
    
    if not contact_rows:
        print("No contact data found.")
        return

    contact_headers = contact_rows[0]
    contacts_df = pd.DataFrame(contact_rows[1:], columns=contact_headers)
    
    # Mapping unique names to their full contact dict
    teacher_map = {}
    for _, row in contacts_df.iterrows():
        full_name = f"{row['First Name']} {row['Last Name']}".strip()
        teacher_map[full_name] = row.to_dict()

    # 2. Fetch Signup Data
    signup_range = f"'{SIGNUP_SHEET}'!A1:Z50" # Adjust range as needed
    signup_result = sheets_service.spreadsheets().values().get(
        spreadsheetId=SPREADSHEET_ID, range=signup_range).execute()
    signup_rows = signup_result.get('values', [])

    if len(signup_rows) < 4:
        print("No signup data found.")
        return

    # Timezone dropdown row is at index 2 (Row 3); Header is at index 3 (Row 4)
    timezone_row = signup_rows[2]
    header_row = signup_rows[3]
    time_slots = {}  # col_index -> (start_iso, end_iso, duration, tz_offset)
    for i, header in enumerate(header_row):
        if i < 2:
            continue  # Skip first two columns (Instructions/Dates)
        start_iso, end_iso, duration = parse_time_slot(header)
        if start_iso:
            tz_str = timezone_row[i] if i < len(timezone_row) else ""
            tz_offset = parse_timezone(tz_str)
            if not tz_offset:
                print(
                    f"Warning: Missing or invalid timezone '{tz_str}' at "
                    f"column {col_to_letter(i + 1)}; defaulting to -05:00."
                )
                tz_offset = '-05:00'
            time_slots[i] = (start_iso, end_iso, duration, tz_offset)

    # 3. Iterate and Process
    errors = []
    events_to_create = []
    preview_data = []

    for row_idx, row in enumerate(signup_rows):
        if row_idx < 4:
            continue  # Skip instructions, timezone row, and headers
        
        # Column B (idx 1) is Date: "Weekday, YYYY-MM-DD"
        if len(row) < 2: continue
        date_raw = row[1]
        date_match = re.search(r'\d{4}-\d{2}-\d{2}', date_raw)
        if not date_match: continue
        date_str = date_match.group(0)
        
        day_of_week = date_raw.split(',')[0].strip()

        for col_idx, teacher_name in enumerate(row):
            if col_idx not in time_slots: continue
            if not teacher_name or teacher_name.strip() == "": continue
            
            teacher_name = teacher_name.strip()
            
            # Filter if test_teacher is provided
            if test_teacher and teacher_name != test_teacher:
                continue

            if teacher_name not in teacher_map:
                r1c1 = f"R{row_idx+1}C{col_idx+1}"
                errors.append(f"Error: No email found for '{teacher_name}' at {r1c1}")
                continue
            
            contact_info = teacher_map[teacher_name]
            start_time_iso, end_time_iso, duration, tz_offset = time_slots[col_idx]

            row_data = {
                "Date": date_str,
                "Day": day_of_week,
                "Start": start_time_iso,
                "End": end_time_iso,
                "Duration": duration,
                "TimezoneOffset": tz_offset,
                "Contact": contact_info,
            }

            try:
                event_data = prepare_event_body(row_data, template_str)
                
                # Test Mode Enhancements: Prefix summary and remove attendees if --limit is used
                if limit is not None:
                    event_data['summary'] = f"TEST: {event_data.get('summary', '')}"
                    event_data['attendees'] = []

                events_to_create.append(event_data)

                # Collect preview info
                preview_data.append({
                    "Event Name": event_data.get('summary'),
                    "Event Start Time": event_data['start'].get('dateTime'),
                    "Event End Time": event_data['end'].get('dateTime'),
                    "Event Guest Name(s)": ", ".join([a.get('email', '') for a in event_data.get('attendees', [])])
                })
            except Exception as e:
                r1c1 = f"R{row_idx+1}C{col_idx+1}"
                print(f"\nERROR: Failed to parse generated JSON for {teacher_name} at {r1c1}")
                print(f"Parsing error: {str(e)}")
                # Potentially print the failing JSON for debugging
                # print(f"Offending JSON:\n{event_json_str}")
                continue

    # 4. Report Errors
    if errors:
        print("\n--- Matching Errors ---")
        for err in errors:
            print(err)

    # 5. Confirmation and Limiting
    if not events_to_create:
        print("\nNo events found to create.")
        return

    # Display Preview Table
    df_preview = pd.DataFrame(preview_data)
    print("\n--- Event Preview ---")
    print(df_preview.to_string(index=False))
    print(f"\nTotal events found: {len(events_to_create)}")

    if limit:
        print(f"Limit applied: only the first {limit} event(s) will be processed.")
        events_to_create = events_to_create[:limit]

    # Ask for confirmation if running live
    if not dry_run:
        confirm = input(f"\nProceed with creating {len(events_to_create)} events? (y/n): ")
        if confirm.lower() != 'y':
            print("Operation cancelled by user.")
            return

        # 6. Create Events
        created_records = create_scheduled_events(calendar_service, CALENDAR_ID, events_to_create, CREATED_EVENTS_CSV)
        
        if created_records:
            print(f"\nSuccessfully created {len(created_records)} new events.")
    else:
        print("\n[DRY RUN] No events were created.")

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Sync Spreadsheet to Google Calendar.')
    parser.add_argument('--run', action='store_true', help='Actually create events in the calendar.')
    parser.add_argument('--test', action='store_true', help='Only process events for Stephen Holsenbeck.')
    parser.add_argument('--limit', type=int, help='Limit the number of events to create.')
    
    args = parser.parse_args()
    
    main(dry_run=not args.run, test_teacher="Stephen Holsenbeck" if args.test else None, limit=args.limit)
