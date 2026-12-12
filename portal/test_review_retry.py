from unittest.mock import patch
from django.db import OperationalError
from django.test import SimpleTestCase
from . import telegram_review_handler as handler


class ReviewRetryTests(SimpleTestCase):
    def test_only_confirmed_deadlock_retries_a_bound_decision(self):
        args=(71,71,'private',33,'pr:12:1:approvep:90')
        with patch.object(handler,'telegram_action',side_effect=[OperationalError(1213,'deadlock'),{'text':'done'}]) as call:
            self.assertEqual(handler._db(call,*args),{'text':'done'})
            self.assertEqual(call.call_count,2)

    def test_ambiguous_network_failure_does_not_repeat_a_decision(self):
        with patch.object(handler,'telegram_action',side_effect=OperationalError(2013,'connection lost')) as call:
            with self.assertRaises(OperationalError):
                handler._db(call,71,71,'private',33,'pr:12:1:approvep:90')
            self.assertEqual(call.call_count,1)
