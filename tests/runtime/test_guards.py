"""Run in the patched image, with --network none and no provider credentials."""
import asyncio
import types
import unittest
from unittest.mock import patch

from decepticon.middleware.budget import (
    BudgetAccountingUnavailable, BudgetEnforcementMiddleware, BudgetExceeded,
    _default_litellm_spend_provider,
)


class BudgetTests(unittest.TestCase):
    def middleware(self, provider):
        return BudgetEnforcementMiddleware(engagement_cap_usd=1, spend_provider=provider)

    def test_sync_outage_never_calls_model(self):
        middleware = self.middleware(lambda _: (_ for _ in ()).throw(OSError('offline')))
        with patch.object(middleware, '_reject_if_spend_untracked'), self.assertRaises(BudgetAccountingUnavailable):
            middleware.wrap_model_call(types.SimpleNamespace(state={}), lambda _: self.fail('model called'))

    def test_async_outage_never_calls_model(self):
        middleware = self.middleware(lambda _: (_ for _ in ()).throw(OSError('offline')))
        async def handler(_):
            self.fail('model called')
        with patch.object(middleware, '_reject_if_spend_untracked'), self.assertRaises(BudgetAccountingUnavailable):
            asyncio.run(middleware.awrap_model_call(types.SimpleNamespace(state={}), handler))

    def test_previous_success_does_not_hide_outage(self):
        values = iter([0, OSError('offline')])
        def provider(_):
            value = next(values)
            if isinstance(value, Exception): raise value
            return value
        middleware = self.middleware(provider)
        middleware._check_one('engagement', 'job', 1)
        with self.assertRaises(BudgetAccountingUnavailable):
            middleware._check_one('engagement', 'job', 1)

    def test_invalid_spend_is_blocked(self):
        for value in [float('nan'), float('inf'), -1, None, 'broken']:
            with self.subTest(value=value), self.assertRaises(BudgetAccountingUnavailable):
                self.middleware(lambda _: value)._check_one('engagement', 'job', 1)

    def test_zero_allowed_and_cap_blocks(self):
        self.middleware(lambda _: 0)._check_one('engagement', 'job', 1)
        with self.assertRaises(BudgetExceeded):
            self.middleware(lambda _: 1)._check_one('engagement', 'job', 1)

    def test_disabled_budget_needs_no_accounting(self):
        middleware = BudgetEnforcementMiddleware(engagement_cap_usd=0, per_agent_cap_usd=0,
            spend_provider=lambda _: self.fail('accounting queried'))
        self.assertEqual(middleware.wrap_model_call(object(), lambda _: 'ok'), 'ok')

    def test_real_provider_response_validation(self):
        config = types.SimpleNamespace(llm=types.SimpleNamespace(proxy_url='http://offline', proxy_api_key='fixture'))
        cases = [({}, True), ([{}], True),
                 ([{'individual_request_tag':'job','total_spend':None}], True),
                 ([{'individual_request_tag':'job','total_spend':'nan'}], True),
                 ([], False), ([{'individual_request_tag':'job','total_spend':0.25}], False)]
        for body, fails in cases:
            response = types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)
            with self.subTest(body=body), patch('decepticon_core.utils.config.load_config', return_value=config), patch('httpx.get', return_value=response):
                if fails:
                    with self.assertRaises(BudgetAccountingUnavailable): _default_litellm_spend_provider('job')
                else:
                    self.assertEqual(_default_litellm_spend_provider('job'), 0 if body == [] else .25)
        with patch('decepticon_core.utils.config.load_config', return_value=config), patch('httpx.get', side_effect=OSError('offline')):
            with self.assertRaises(BudgetAccountingUnavailable): _default_litellm_spend_provider('job')
