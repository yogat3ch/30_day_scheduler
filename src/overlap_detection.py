import os
import pandas as pd
import datetime
from utils_calendar_general import fetch_calendar_events

def update_created_events_csv(calendar_service, calendar_id, csv_path):
    """
    Fetches events from Google Calendar and updates the local CSV store.
    """
    print(f"Syncing {csv_path} with Google Calendar...")
    calendar_events = fetch_calendar_events(calendar_service, calendar_id)
    
    records = []
    for event in calendar_events:
        start = event['start'].get('dateTime') or event['start'].get('date')
        records.append({
            'Summary': event.get('summary'),
            'ID': event.get('id'),
            'Begin': start
        })
    
    df_sync = pd.DataFrame(records)
    df_sync.to_csv(csv_path, index=False)
    print(f"Successfully synced {len(records)} events to {csv_path}.")

def check_overlaps(df_pending, df_created):
    """Compares pending events with created events.

    Normalizes timestamps to UTC before comparing so events with different
    UTC offset representations still match accurately.

    Args:
        df_pending: DataFrame of pending events from Google Sheets.
        df_created: DataFrame of existing events from Google Calendar.

    Returns:
        Boolean pandas Series aligned with df_pending indicating overlaps.
    """
    if df_pending.empty:
        return pd.Series([], dtype=bool)
    if df_created.empty:
        return pd.Series([False] * len(df_pending), index=df_pending.index)

    created_utc = pd.to_datetime(
        df_created['Begin'], utc=True, errors='coerce'
    )
    pending_utc = pd.to_datetime(
        df_pending['Begin'], utc=True, errors='coerce'
    )

    def is_match(row):
        row_utc = pending_utc.loc[row.name]
        if pd.isna(row_utc):
            time_mask = df_created['Begin'].astype(str).str.startswith(
                str(row['Begin'])
            )
        else:
            time_mask = created_utc == row_utc
        mask = (df_created['Summary'] == row['Summary']) & time_mask
        return mask.any()

    return df_pending.apply(is_match, axis=1)
