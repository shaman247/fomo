"""Donation pricing on an attendable program is not a goods-intake window."""
import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import processor

class DonationPricedProgramsTests(unittest.TestCase):
    def test_reviewed_kala_classes_survive_with_or_without_body(self):
        for name in ('Heated Vinyasa (Donation Accepted)', 'Meditation Donation Accepted',
                     'Yin Yoga (Donation Accepted)'):
            for description in (None, 'No description available.', 'A guided yoga or meditation class.'):
                with self.subTest(name=name,description=description):
                    self.assertIsNone(processor.which_junk_rule(name,description))

    def test_other_terminal_program_payment_notes_survive(self):
        for name in ('Community Concert (Donations Accepted)', 'Poetry Workshop [Donation Accepted]',
                     'History Talk Donations Accepted', 'Evening Meditation (DONATIONS ACCEPTED)'):
            with self.subTest(name=name):
                self.assertIsNone(processor.which_junk_rule(name))

    def test_actual_donation_acceptance_notices_still_drop(self):
        for name in ('Donations Accepted', 'Book Donations Accepted', 'Jewelry Donations Accepted',
                     'Friends Book Sale Donations Accepted', 'Clothing Donations Accepted',
                     'Yoga Mat Donations Accepted', 'Meditation Cushion Donations Accepted',
                     'Workshop Supplies Donations Accepted', 'Concert Ticket Donations Accepted',
                     'Yoga Donations Accepted for the Shelter'):
            with self.subTest(name=name):
                self.assertEqual(processor.which_junk_rule(name),'non_event_name')

    def test_dropoff_notices_remain_excluded(self):
        for name in ('Donation Drop-Off', 'Book Donations Drop Off', 'Clothing Donation Dropoff',
                     'Yoga Mat Donation Drop-Off', 'Donation Drop-Off: Yoga Class'):
            with self.subTest(name=name):
                self.assertEqual(processor.which_junk_rule(name),'non_event_name')

    def test_pricing_exception_never_exempts_other_junk(self):
        for name in ('Canceled: Yin Yoga (Donation Accepted)', 'HOLD: Meditation Donation Accepted',
                     'Private Booking: Yoga (Donation Accepted)'):
            with self.subTest(name=name):
                self.assertIsNotNone(processor.which_junk_rule(name))

if __name__=='__main__':
    unittest.main()
