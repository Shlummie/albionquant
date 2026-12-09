"""Regression checks: stale community prices may produce planning estimates,
never falsely verified trades or fictitious order-book depth."""
import unittest

import test_refining as fixtures
NOW = fixtures.NOW


class PublicRefiningEstimatesTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.RefiningTests()
        self.fixture.setUp()
        self.fixture.settings['max_output_units'] = 2000
        for row in self.fixture.markets:
            row.update(
                bid_seen=NOW-5*3600, ask_seen=NOW-5*3600,
                bid_source='public', ask_source='public',
                bid_depth_source='missing', ask_depth_source='missing',
                bid_orders=[], ask_orders=[])

    def plan(self, **settings):
        return self.fixture.plan(**settings)

    def test_estimates_public_prices_without_pretending_to_be_executable(self):
        p = self.plan()
        self.assertFalse(p['ready'])
        self.assertEqual(p['quantity'], 0)
        self.assertIsNone(p['capital_required'])
        e = p['estimate']
        self.assertIsNotNone(e)
        self.assertGreater(e['quantity'], 0)
        self.assertIsNone(p['output']['depth'])
        self.assertIsNone(e['output']['depth'])
        self.assertEqual(e['material_cost'], 280 * e['quantity'])
        self.assertEqual(e['focus_used'], 54*e['quantity'])
        self.assertAlmostEqual(e['incremental_profit_per_focus'], e['incremental_focus_profit']/e['focus_used'])
        self.assertEqual(len(e['inputs']), 2)
        self.assertGreater(e['profit_after_buffer'], 0)
        self.assertTrue(any('confirm current prices' in w for w in p['estimate_warnings']))
        self.assertTrue(any('quantity not verified' in w for w in p['estimate_warnings']))

    def test_older_than_estimate_cutoff_never_sizes(self):
        self.assertIsNotNone(self.plan()['estimate'])
        self.assertIsNone(self.plan(max_estimate_quote_age_hours=1)['estimate'])
        self.assertTrue(any('estimate age limit' in w for w in self.plan(max_estimate_quote_age_hours=1)['estimate_blockers']))

    def test_stale_24_hours_cutoff_does_not_become_fresh_on_download(self):
        self.fixture.markets[0]['ask_seen'] = NOW - 25*3600
        self.assertIsNone(self.plan()['estimate'])
        self.assertIsNotNone(self.plan(max_estimate_quote_age_hours=36)['estimate'])
        self.assertFalse(self.plan(max_estimate_quote_age_hours=36)['ready'])

    def test_output_liquidity_and_volatility_are_real_filters(self):
        self.fixture.markets[-1]['history']['total_volume'] = 14*16
        self.assertIsNone(self.plan()['estimate'])
        self.assertTrue(any('below your minimum' in r for r in self.plan()['estimate_blockers']))
        self.fixture.markets[-1]['history']['total_volume'] = 14*50000
        self.fixture.markets[-1]['history']['volatility_daily'] = .4
        self.assertIsNone(self.plan()['estimate'])

    def test_cap_by_known_volume_when_depth_unknown(self):
        # Total daily 20 units of T4_HIDE / 2 hide per final leather at 5% = 0
        self.fixture.markets[0]['history']['total_volume'] = 14*30
        p = self.plan(min_daily_volume=0)
        self.assertIsNone(p['estimate'])
        self.fixture.markets[0]['history']['total_volume'] = 14*80
        p = self.plan(min_daily_volume=0)
        self.assertIsNotNone(p['estimate'])
        self.assertEqual(p['estimate']['caps']['historical_volume'],2)
        self.assertEqual(p['estimate']['quantity'],2)

    def test_cash_and_fee_still_block_a_planning_scenario(self):
        self.assertIsNone(self.plan(cash_budget=0)['estimate'])
        self.assertIsNone(self.plan(station_fees={'3008':None})['estimate'])

    def test_volume_cap_applies_even_when_no_material_history(self):
        for row in self.fixture.markets[:-1]:
            row['history'] = {}
        p = self.plan()
        self.assertIsNotNone(p['estimate'])
        self.assertTrue(any('volume history' in w for w in p['estimate_warnings']))
        self.assertLessEqual(p['estimate']['quantity'],self.fixture.settings['max_output_units'])

    def test_summary_and_sort_prioritize_estimates_over_thin_reference(self):
        r = self.fixture.result()
        self.assertEqual(r['summary']['eligible'],0)
        self.assertEqual(r['summary']['estimates'],1)
        self.assertIsNotNone(r['summary']['best_estimate'])
        self.assertEqual(r['plans'][0]['item_id'],'T4_LEATHER')

    def test_return_retain_mode_keeps_cash_separate_from_inventory(self):
        p = self.plan(return_mode='retain')
        e = p['estimate']
        self.assertIsNotNone(e)
        self.assertEqual(e['return_sale_revenue'],0)
        self.assertGreater(e['retained_material_value'],0)
        self.assertLess(e['cash_profit'],e['economic_profit'])

if __name__=='__main__':unittest.main()
