"""BL90 (a): subscription products are not events; talks about subscriptions are."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import processor


class SubscriptionJunkTest(unittest.TestCase):
    def test_subscription_products_drop(self):
        for name, desc in (
            ('Library Book Subscription Box: Winter Wonderland Box',
             "Kids ages 5-12 sign up for a children's subscription box with a library book."),
            ('Hoch Concert Series Subscription 26-27 Season',
             'A subscription to the Hoch Chamber Music Series, offering three concerts at one price.'),
            ('2026-27 The Met Live in HD Subscription', 'Save with a season subscription.'),
        ):
            with self.subTest(name=name):
                self.assertTrue(processor.is_obvious_non_event(name, desc))
                self.assertEqual(processor.which_junk_rule(name, desc), 'non_event_name')

    def test_real_events_pass(self):
        for name in ('Tech Talks: Why Is Everything a Subscription Now?',
                     'Tween Book Box (Grades 4-6)',
                     'Decorated Trinket Box',
                     'Book Bundles to Go Story Hour'):
            with self.subTest(name=name):
                self.assertIsNone(processor.which_junk_rule(name, 'A talk with Q&A.'))


if __name__ == '__main__':
    unittest.main()
