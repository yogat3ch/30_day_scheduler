import os
import sys
import unittest
from unittest.mock import MagicMock

import pandas as pd

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src'))
)

from google_sheets_data import fetch_google_sheets_data
from overlap_detection import check_overlaps
from sync_scheduler import (
    parse_time_slot,
    parse_timezone,
    prepare_event_body,
    validate_template,
)


class TestTimezoneAndTimeParsing(unittest.TestCase):
    """Tests for parse_timezone and parse_time_slot."""

    def test_parse_timezone_valid(self):
        """Extracts UTC offsets from standard dropdown strings."""
        self.assertEqual(parse_timezone('EST (UTC-05:00)'), '-05:00')
        self.assertEqual(parse_timezone('GMT (UTC+00:00)'), '+00:00')
        self.assertEqual(parse_timezone('ACDT (UTC+10:30)'), '+10:30')

    def test_parse_timezone_invalid(self):
        """Returns None for empty or malformed timezone strings."""
        self.assertIsNone(parse_timezone(''))
        self.assertIsNone(parse_timezone(None))
        self.assertIsNone(parse_timezone('EST'))

    def test_parse_time_slot_24h_range(self):
        """Parses 24-hour time ranges with and without colons."""
        self.assertEqual(parse_time_slot('0700 - 0745'), ('07:00', '07:45', 45))
        self.assertEqual(
            parse_time_slot('13:30 - 14:15'), ('13:30', '14:15', 45)
        )

    def test_parse_time_slot_12h_range(self):
        """Parses conventional 12-hour ranges with shared or explicit am/pm."""
        self.assertEqual(
            parse_time_slot('7 - 7:45 am'), ('07:00', '07:45', 45)
        )
        self.assertEqual(
            parse_time_slot('11:30 - 12:15 pm'), ('11:30', '12:15', 45)
        )
        self.assertEqual(
            parse_time_slot('7 am - 7:45 am'), ('07:00', '07:45', 45)
        )
        self.assertEqual(
            parse_time_slot('12 - 1 pm'), ('12:00', '13:00', 60)
        )

    def test_parse_time_slot_single_fallback(self):
        """Falls back to 10-minute duration for single times."""
        self.assertEqual(parse_time_slot('0700'), ('07:00', '07:10', 10))
        self.assertEqual(parse_time_slot('7 am'), ('07:00', '07:10', 10))
        self.assertEqual(parse_time_slot('7:30 pm'), ('19:30', '19:40', 10))

    def test_parse_time_slot_invalid(self):
        """Returns (None, None, None) when no valid time is present."""
        self.assertEqual(parse_time_slot(''), (None, None, None))
        self.assertEqual(parse_time_slot('Notes'), (None, None, None))


class TestSheetFetchingAndEvents(unittest.TestCase):
    """Tests for sheet parsing, event preparation, and overlap detection."""

    def test_prepare_event_body_uses_tz_offset(self):
        """Template substitution embeds UTC offset and omits hardcoded timeZone."""
        template_path = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                '..',
                '_calendar_event_template.jsonc',
            )
        )
        template_str = validate_template(template_path)
        row = {
            'Date': '2027-01-01',
            'Day': 'Friday',
            'Start': '07:00',
            'End': '07:45',
            'Duration': 45,
            'TimezoneOffset': '-06:00',
            'Contact': {
                'First Name': 'Jane',
                'Last Name': 'Doe',
                'Pronouns': 'she/her',
                'Email Address': 'jane@example.com',
                'Bio': 'Teacher bio',
            },
        }
        body = prepare_event_body(row, template_str)
        self.assertEqual(body['start'], {'dateTime': '2027-01-01T07:00:00-06:00'})
        self.assertEqual(body['end'], {'dateTime': '2027-01-01T07:45:00-06:00'})

    def test_fetch_google_sheets_data_new_layout(self):
        """Reads row 3 timezones, row 4 headers, and row 5+ signups."""
        contact_values = [
            ['First Name', 'Last Name', 'Pronouns', 'Email Address', 'Bio'],
            ['Jane', 'Doe', 'she/her', 'jane@example.com', 'Bio'],
        ]
        signup_values = [
            ['Instructions'],
            ['More instructions'],
            ['', 'Timezone', 'EST (UTC-05:00)', 'CST (UTC-06:00)'],
            ['Day', 'Date', '0700 - 0745', '7 - 7:45 am'],
            ['Friday', 'Friday, 2027-01-01', 'Jane Doe', 'Jane Doe'],
        ]

        mock_values = MagicMock()
        mock_values.get.return_value.execute.side_effect = [
            {'values': contact_values},
            {'values': signup_values},
        ]
        mock_service = MagicMock()
        mock_service.spreadsheets.return_value.values.return_value = mock_values

        df_pending, _ = fetch_google_sheets_data(
            mock_service, 'sheet_id', 'Signup', 'Teacher Contact', ''
        )
        self.assertEqual(len(df_pending), 2)
        self.assertEqual(df_pending.iloc[0]['Begin'], '2027-01-01T07:00:00-05:00')
        self.assertEqual(df_pending.iloc[1]['Begin'], '2027-01-01T07:00:00-06:00')
        self.assertEqual(df_pending.iloc[1]['Duration'], 45)

    def test_check_overlaps_across_timezones(self):
        """Matches equivalent instants represented with different UTC offsets."""
        df_pending = pd.DataFrame([
            {
                'Summary': '45-Minute Guided Session: Jane Doe',
                'Begin': '2027-01-01T07:00:00-06:00',
            },
            {
                'Summary': '45-Minute Guided Session: Jane Doe',
                'Begin': '2027-01-02T07:00:00-06:00',
            },
        ])
        df_created = pd.DataFrame([
            {
                'Summary': '45-Minute Guided Session: Jane Doe',
                'Begin': '2027-01-01T08:00:00-05:00',
            }
        ])
        overlaps = check_overlaps(df_pending, df_created)
        self.assertEqual(overlaps.tolist(), [True, False])


if __name__ == '__main__':
    unittest.main()
