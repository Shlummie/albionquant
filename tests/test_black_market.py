"""Black Market scout, public ingestion, price provenance and HTTP integration."""
import json
from pathlib import Path
import tempfile
import time
import datetime as dt
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen, Request

from urllib.parse import urlsplit, parse_qs

from siphoned.black_market import (AUTO_SCAN_INTERVAL, BM_ID, BUY_CITIES, DEFAULT_PROFILE, HOT_REFRESH, RESTORE_WINDOW,
                                   gear_catalog, item_type, max_buy, normalize_snapshot, rank_rows, value_quote,
                                   validate_profile)
from siphoned.server import Store, make_server

# These tests use small prices; the shipped default ignores orders below 1M.
LOW=validate_profile({},{'min_bm_price':10000})

NOW=time.time()
NAME="Grandmaster's Broadsword"
ITEM='T7_MAIN_SWORD'
GEAR={"items": {ITEM:{"name":NAME,"index":"1"},
                'T8_ARMOR_LEATHER_SET1@2':{"name":"Elder's Mercenary Jacket","index":"2"},
                'T5_HIDE':{"name":"Heavy Hide","index":"3"},
                'T5_2H_TOOL_TRACKING':{"name":"Tracking Toolkit","index":"4"}},
      "by_index": {"1":ITEM,"2":'T8_ARMOR_LEATHER_SET1@2'}}


def fake_price(city, price, field, qual=1, item=ITEM, stamp=None):
    if stamp is None: stamp=dt.datetime.fromtimestamp(NOW-60,dt.timezone.utc).isoformat()
    return {'city':city,'item_id':item,'quality':qual,'buy_price_max':price if field=='bid' else 0,
            'sell_price_min':price if field=='ask' else 0,
            'buy_price_max_date':stamp if field=='bid' else '0001-01-01T00:00:00',
            'sell_price_min_date':stamp if field=='ask' else '0001-01-01T00:00:00'}


class BMLogicTests(unittest.TestCase):
    def test_catalog_filters_equipment_and_has_priority(self):
        rows=gear_catalog(GEAR)
        self.assertEqual({x[0] for x in rows},{ITEM,'T8_ARMOR_LEATHER_SET1@2'})
        self.assertEqual(rows[0][0],'T8_ARMOR_LEATHER_SET1@2')

    def test_validate_invalid_cities_and_negative_costs(self):
        with self.assertRaises(ValueError):validate_profile({}, {'cities':['3003']})
        with self.assertRaises(ValueError):validate_profile({}, {'cities':['3005','3005']})
        with self.assertRaises(ValueError):validate_profile({}, {'transport_per_item': -4})
        result=validate_profile({}, {'cities':['3005'],'tax_rate':.08})
        self.assertEqual(result['tax_rate'],.08)

    def test_only_bm_bid_and_city_ask_are_used(self):
        stamp=None
        rows=[fake_price('Black Market',100000,'bid'),fake_price('Martlock',72000,'ask'),
              fake_price('Caerleon',80000,'ask'),fake_price('Black Market',40000,'ask'),
              fake_price('Martlock',99000,'bid'),fake_price('Martlock',123,'ask',qual=5),
              fake_price('Martlock',124,'ask',item='T7_HIDE')]
        got=normalize_snapshot(rows,[ITEM],NOW)
        self.assertEqual(got[(ITEM,1,'3003','bid')][0],100000)
        self.assertEqual(got[(ITEM,1,'3008','ask')][0],72000)
        self.assertEqual(len(got),4) # includes separate quality 5 ask

    def test_stale_and_future_invalid_do_not_replace(self):
        rows=[fake_price('Black Market',90000,'bid',stamp='0001-01-01T00:00:00'),
              fake_price('Martlock',10,'ask',stamp='2090-02-01T00:00:00')]
        self.assertEqual(normalize_snapshot(rows,[ITEM],NOW),{})

    def test_rank_calculates_tax_buffer_risk_and_city(self):
        quotes={(ITEM,1,BM_ID,'bid'):[{'price':100000,'seen':NOW-10,'source':'public','depth':None}],
                (ITEM,1,'3008','ask'):[{'price':72000,'seen':NOW-20,'source':'public','depth':None}],
                (ITEM,1,'3005','ask'):[{'price':80000,'seen':NOW-20,'source':'public','depth':None}]}
        s=validate_profile({}, {'transport_per_item':500,'min_bm_price':10000})
        rows, counts=rank_rows([(ITEM,NAME,7,0)],quotes,s,NOW)
        self.assertEqual(rows[0]['best_city']['city'],'Martlock')
        self.assertEqual(rows[0]['net_profit'],21500)
        self.assertTrue(rows[0]['eligible'])
        self.assertEqual(counts['within_filters'],1)
        self.assertEqual(rows[0]['bm_depth'],None)

    def test_no_ask_still_shows_bm_price_and_search_candidate(self):
        q={(ITEM,1,BM_ID,'bid'):[{'price':150000,'seen':NOW-20,'source':'public'}]}
        rows, _=rank_rows([(ITEM,NAME,7,0)],q,LOW,NOW)
        self.assertEqual(rows[0]['bm_bid'],150000)
        self.assertIsNone(rows[0]['net_profit'])
        self.assertFalse(rows[0]['eligible'])

    def test_outdated_bm_not_eligible(self):
        q={(ITEM,1,BM_ID,'bid'):[{'price':150000,'seen':NOW-5*86400,'source':'public'}],
           (ITEM,1,'3008','ask'):[{'price':20000,'seen':NOW-10,'source':'public'}]}
        rows,_=rank_rows([(ITEM,NAME,7,0)],q,LOW,NOW)
        self.assertFalse(rows[0]['eligible'])
        self.assertEqual(rows[0]['bm_fresh'],False)

    def test_depth_is_not_invented(self):
        q={(ITEM,1,BM_ID,'bid'):[{'price':100000,'seen':NOW-20,'source':'public','depth':None}]}
        rows,_=rank_rows([(ITEM,NAME,7,0)],q,LOW,NOW)
        self.assertIsNone(rows[0]['bm_depth'])

    def row_at(self, settings, bid, ask):
        q={(ITEM,1,BM_ID,'bid'):[{'price':bid,'seen':NOW-10,'source':'public'}],
           (ITEM,1,'3008','ask'):[{'price':ask,'seen':NOW-10,'source':'public'}]}
        return rank_rows([(ITEM,NAME,7,0)],q,settings,NOW)[0][0]

    def test_max_buy_is_the_highest_city_price_that_passes_both_filters(self):
        cases=[({'min_profit':10000,'min_margin':.2,'transport_per_item':500},100000,77916),  # margin binds
               ({'min_profit':30000,'min_margin':.05,'transport_per_item':500},100000,63500),  # profit binds
               ({'tax_rate':.04,'buffer':.01,'min_margin':.25},100000,None),  # exact 76,000 boundary
               ({},494950,465253)]
        for updates,bid,expected in cases:
            s=validate_profile({},dict(updates,min_bm_price=0))
            with self.subTest(updates=updates):
                limit=max_buy(bid,s)
                if expected is not None:self.assertEqual(limit,expected)
                row=self.row_at(s,bid,limit)
                self.assertEqual(row['max_buy'],limit)
                self.assertTrue(row['eligible'],'a city price exactly at max_buy passes')
                self.assertFalse(self.row_at(s,bid,limit+1)['eligible'],'one silver more fails')

    def test_max_buy_is_null_when_never_profitable(self):
        s=validate_profile({},{'min_bm_price':0,'min_profit':50000})
        self.assertIsNone(max_buy(40000,s))
        self.assertIsNone(self.row_at(s,40000,1)['max_buy'])
        self.assertIsNone(max_buy(1000,validate_profile({},{'transport_per_item':2000})))

    def test_real_api_response_shape(self):
        # Trimmed from a real /api/v2/stats/prices response (dates are UTC without a zone).
        payload=[
            {'item_id':'T6_MAIN_SWORD','city':'Black Market','quality':1,'sell_price_min':0,
             'sell_price_min_date':'0001-01-01T00:00:00','sell_price_max':0,'sell_price_max_date':'0001-01-01T00:00:00',
             'buy_price_min':47350,'buy_price_min_date':'2026-10-26T13:40:00','buy_price_max':47350,
             'buy_price_max_date':'2026-10-26T13:40:00'},
            {'item_id':'T6_MAIN_SWORD','city':'Fort Sterling','quality':2,'sell_price_min':39999,
             'sell_price_min_date':'2026-10-25T23:25:00','sell_price_max':41000,'sell_price_max_date':'2026-10-25T23:25:00',
             'buy_price_min':20000,'buy_price_min_date':'2026-10-26T10:00:00','buy_price_max':30000,
             'buy_price_max_date':'2026-10-26T10:00:00'}]
        now=dt.datetime(2026,10,26,15,tzinfo=dt.timezone.utc).timestamp()
        got=normalize_snapshot(payload,['T6_MAIN_SWORD'],now)
        self.assertEqual(got, {
            ('T6_MAIN_SWORD',1,BM_ID,'bid'):(47350.0,dt.datetime(2026,10,26,13,40,tzinfo=dt.timezone.utc).timestamp()),
            ('T6_MAIN_SWORD',2,'4002','ask'):(39999.0,dt.datetime(2026,10,25,23,25,tzinfo=dt.timezone.utc).timestamp())})

    def test_own_observations_always_beat_public_and_newest_own_wins(self):
        key=(ITEM,1,'3008','ask')
        def pick(*quotes):
            return value_quote({key:[{'price':p,'seen':seen,'source':src} for p,seen,src in quotes]},ITEM,1,'3008','ask',NOW)
        self.assertEqual(pick((1,NOW-50,'public'),(2,NOW-50,'local'),(3,NOW-50,'checked manually'))['price'],3)
        self.assertEqual(pick((1,NOW-50,'public'),(2,NOW-50,'local'))['price'],2)
        # A Data Client capture from 4 days ago still beats a public snapshot from 10 seconds ago.
        self.assertEqual(pick((1,NOW-10,'public'),(2,NOW-4*86400,'local'))['price'],2)
        self.assertEqual(pick((1,NOW-10,'public'),(3,NOW-4*86400,'checked manually'))['price'],3)
        self.assertEqual(pick((1,NOW-10,'local'),(3,NOW-90,'checked manually'))['price'],1)
        self.assertEqual(pick((1,NOW-10,'public'),(4,NOW-5,'public'))['price'],4)  # no own price: newest public

    def test_shortlist_keeps_profitable_rows_below_the_bid_cut(self):
        items=[('T8_MAIN_A',"A",8,0),('T8_MAIN_B',"B",8,0),('T8_MAIN_C',"C",8,0)]
        q={}
        for item,bid,ask in [('T8_MAIN_A',900000,950000),('T8_MAIN_B',800000,850000),('T8_MAIN_C',100000,50000)]:
            q[(item,1,BM_ID,'bid')]=[{'price':bid,'seen':NOW-20,'source':'public'}]
            q[(item,1,'3008','ask')]=[{'price':ask,'seen':NOW-20,'source':'public'}]
        rows,counts=rank_rows(items,q,LOW,NOW,limit=2)
        self.assertEqual([r['item_id'] for r in rows],['T8_MAIN_A','T8_MAIN_B','T8_MAIN_C'])
        self.assertTrue(rows[2]['eligible'])
        self.assertEqual(counts['within_filters'],1)

    def test_filter_validation(self):
        s=validate_profile({},{'tiers':[8,8,7],'enchantments':[4,0],'item_types':['cape','weapon'],'qualities':[5,1,5]})
        self.assertEqual((s['tiers'],s['enchantments'],s['item_types'],s['qualities']),([7,8],[0,4],['weapon','cape'],[1,5]))
        self.assertEqual(validate_profile({},{})['tiers'],[4,5,6,7,8])
        for bad in [{'tiers':[]},{'tiers':[9]},{'tiers':['8']},{'tiers':[True]},{'tiers':8},{'enchantments':[5]},
                    {'item_types':['sword']},{'item_types':'weapon'},{'qualities':[0]},{'qualities':[1.0]}]:
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                validate_profile({},bad)

    def test_item_types_come_from_the_catalog_id(self):
        for item_id,kind in [('T8_MAIN_SWORD','weapon'),('T8_2H_BOW@3','weapon'),('T6_OFF_SHIELD','offhand'),
                             ('T7_HEAD_PLATE_SET1','head'),('T8_ARMOR_LEATHER_SET1@2','armor'),
                             ('T5_SHOES_CLOTH_SET1','shoes'),('T8_BAG@4','bag'),('T6_CAPE','cape'),
                             ('T8_CAPEITEM_FW_LYMHURST@2','cape')]:
            self.assertEqual(item_type(item_id),kind,item_id)

    def test_filters_apply_before_the_shortlist_cut(self):
        items=[('T7_MAIN_A',"A",7,0),('T7_MAIN_B',"B",7,1),('T7_HEAD_C',"C",7,0),
               ('T8_MAIN_D',"D",8,0),('T8_ARMOR_E@2',"E",8,2)]
        q={}
        for item,bid in [('T7_MAIN_A',900000),('T7_MAIN_B',850000),('T7_HEAD_C',800000),
                         ('T8_MAIN_D',300000),('T8_ARMOR_E@2',200000)]:
            for qual in (1,2):
                q[(item,qual,BM_ID,'bid')]=[{'price':bid-qual,'seen':NOW-20,'source':'public'}]
        ids=lambda rows:[(r['item_id'],r['quality']) for r in rows]
        # Unfiltered, a 2-row cut keeps only T7 rows; filtered to T8 the best T8 rows survive it.
        self.assertEqual(ids(rank_rows(items,q,LOW,NOW,limit=2)[0]),[('T7_MAIN_A',1),('T7_MAIN_A',2)])
        rows,counts=rank_rows(items,q,validate_profile(LOW,{'tiers':[8]}),NOW,limit=2)
        self.assertEqual(ids(rows),[('T8_MAIN_D',1),('T8_MAIN_D',2)])
        self.assertEqual(counts['bm_with_bid'],4)
        for updates,expected in [({'enchantments':[2]},[('T8_ARMOR_E@2',1),('T8_ARMOR_E@2',2)]),
                                 ({'item_types':['head','armor'],'qualities':[2]},[('T7_HEAD_C',2),('T8_ARMOR_E@2',2)])]:
            with self.subTest(updates=updates):
                self.assertEqual(ids(rank_rows(items,q,validate_profile(LOW,updates),NOW)[0]),expected)


class BMStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        root=Path(self.temp.name)
        self.meta=root/'metadata.json'
        self.meta.write_text(json.dumps(GEAR))
        self.store=Store(root/'data',self.meta)
        self.feed=self.store.black_market
        self.feed.set_profile('west',{'min_bm_price':10000})
        # Valuable Black Market captures start scans in the background: keep them offline.
        for target in ('siphoned.black_market.fetch_json','siphoned.black_market.time.sleep'):
            patcher=patch(target,return_value=[] if target.endswith('fetch_json') else None)
            patcher.start();self.addCleanup(patcher.stop)

    def tearDown(self):
        self.store.close();self.temp.cleanup()

    def bm_order(self, price, item=ITEM, city='3003', ident=8):
        return {'Id':ident,'ItemTypeId':item,'LocationId':city,'QualityLevel':1,'EnchantmentLevel':0,
                'UnitPriceSilver':price*10000,'Amount':1,'AuctionType':'request'}

    def test_min_bm_price_defaults_to_1m_and_saved_values_win(self):
        self.assertEqual(DEFAULT_PROFILE['min_bm_price'],1000000)
        self.assertEqual(self.feed.profile('east')['min_bm_price'],1000000)
        with self.store.lock:
            # Saved before the default changed: keeps its 30,000. Saved without the key: gets 1M.
            self.store.db.execute("INSERT INTO bm_profile VALUES ('europe',?)",
                                  (json.dumps({**DEFAULT_PROFILE,'min_bm_price':30000}),))
            self.store.db.execute("INSERT INTO bm_profile VALUES ('east',?)",(json.dumps({'buffer':.05}),))
            self.store.db.commit()
        self.assertEqual(self.feed.profile('europe')['min_bm_price'],30000)
        east=self.feed.profile('east')
        self.assertEqual((east['min_bm_price'],east['buffer']),(1000000,.05))
        # Profiles saved before the filters existed load with everything selected.
        self.assertEqual((east['tiers'],east['enchantments'],east['qualities']),([4,5,6,7,8],[0,1,2,3,4],[1,2,3,4,5]))
        self.assertEqual(east['item_types'],['weapon','offhand','head','armor','shoes','bag','cape'])
        self.assertEqual(self.feed.set_profile('east',{'min_bm_price':5000000})['min_bm_price'],5000000)
        self.assertEqual(self.feed.set_profile('east',{'tiers':[8]})['min_bm_price'],5000000)
        self.assertEqual((self.feed.profile('east')['buffer'],self.feed.profile('east')['tiers']),(.05,[8]))

    def test_scans_take_valuable_known_orders_first(self):
        jacket='T8_ARMOR_LEATHER_SET1@2'
        with self.store.lock:
            self.store.db.execute('INSERT INTO bm_quotes VALUES (?,?,?,?,?,?,?,?)',
                                  ('west',jacket,1,BM_ID,'bid',50000000,NOW-60,NOW-60))
            self.store.db.commit()
        with patch.object(self.feed,'trigger'):
            self.store.ingest('west','marketorders.ingest',{'Orders':[self.bm_order(2000000)]},NOW)
            self.store.ingest('west','marketorders.ingest',{'Orders':[self.bm_order(9000000,city='3008',ident=9)]},NOW)
        hot=lambda minimum,now=NOW,**filters:[row[0] for row in self.feed.hot_items(
            'west',now,validate_profile(LOW,dict(filters,min_bm_price=minimum)))]
        # Highest Black Market order first, from public data or the Data Client; city orders don't count.
        self.assertEqual(hot(10000),[jacket,ITEM])
        self.assertEqual(hot(5000000),[jacket])
        # Tier, enchantment and type filters narrow what gets fetched first.
        self.assertEqual(hot(10000,tiers=[7]),[ITEM])
        self.assertEqual(hot(10000,enchantments=[2]),[jacket])
        self.assertEqual(hot(10000,item_types=['weapon']),[ITEM])
        # The scan leads with them; only the discovery part after them moves the cursor.
        with patch.object(self.feed,'_scan') as scan:
            self.assertTrue(self.feed.trigger('west',now=NOW)['started'])
        catalog,offset,advance,hot_count=scan.call_args[0][1:]
        self.assertEqual(([row[0] for row in catalog],offset,advance,hot_count),([jacket,ITEM],0,True,2))
        self.feed._workers.clear()
        self.feed._scan('west',[self.feed.catalog_ids[ITEM],self.feed.catalog_ids[jacket]],0,True,1)
        self.assertEqual(self.feed.progress('west')['cursor'],1)
        # Every fetched item counts as fresh, even when the API had no listings for it.
        self.assertEqual(hot(10000,time.time()),[])
        self.assertEqual(hot(10000,time.time()+HOT_REFRESH+1),[jacket,ITEM])

    def test_valuable_black_market_capture_starts_a_scan(self):
        with patch.object(self.feed,'trigger') as trigger:
            self.store.ingest('west','marketorders.ingest',{'Orders':[self.bm_order(5000)]},NOW)
            self.store.ingest('west','marketorders.ingest',{'Orders':[self.bm_order(900000,city='3008')]},NOW+1)
            self.assertEqual(trigger.call_count,0)
            self.store.ingest('west','marketorders.ingest',{'Orders':[self.bm_order(900000)]},NOW+2)
            self.assertEqual(trigger.call_count,1)
            self.assertEqual(trigger.call_args.kwargs['count'],50)  # only the valuable item: one batch, not 800
            trigger.side_effect=RuntimeError('scanner broke')
            self.assertEqual(self.store.ingest('west','marketorders.ingest',{'Orders':[self.bm_order(800000)]},NOW+3),1)

    def seed(self, now=NOW):
        with self.store.lock:
            for cid,side,price in [('3003','bid',100000),('3008','ask',72000),('3005','ask',79000)]:
                self.store.db.execute('INSERT INTO bm_quotes VALUES (?,?,?,?,?,?,?,?)',
                                      ('west', ITEM,1,cid,side,price,now-300,now))
            self.store.db.commit()

    def buy(self, rid, price=72000, quantity=2, city='3008', **extra):
        return self.feed.run_purchase(dict({'server':'west','item_id':ITEM,'quality':1,'city_id':city,'price':price,
                                            'quantity':quantity,'request_id':rid},**extra),now=NOW)

    def test_purchase_is_idempotent_validated_and_marks_the_item_checked(self):
        first=self.buy('req-0001')['entry_id']
        self.assertEqual(self.buy('req-0001')['entry_id'],first)  # a double click adds nothing
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM bm_run_items').fetchone()[0],1)
        self.assertEqual(self.feed.searches('west')['3008'][ITEM]['status'],'checked')
        for bad in [{'quality':'1'},{'quantity':0},{'quantity':True},{'quantity':1.5},{'city_id':BM_ID},
                    {'price':0},{'request_id':'x'},{'item_id':'T4_GONE'},{'server':'mars'}]:
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                self.buy('req-bad-01',**bad)

    def test_run_values_sales_and_realized_profit(self):
        self.seed()
        entry=self.buy('req-0001')['entry_id']
        run=self.feed.run('west',NOW)
        e=run['entries'][0]
        self.assertEqual((e['order'],e['order_source'],e['est_profit_per_item'],e['warning']),(100000,'public',22000,None))
        self.assertEqual(run['totals'],{'unsold':2,'spent':144000,'expected_value':192000,'expected_profit':44000,
                                        'realized':0,'unpriced':0})
        # Bought above what the order pays after fees: a plain warning, the loss as a positive amount.
        dear=self.buy('req-0002',price=120000,quantity=1)['entry_id']
        self.assertEqual(self.feed.run('west',NOW)['entries'][1]['warning'],
                         'Black Market order is now 100,000: selling loses 26,000.')
        self.feed.run_remove({'server':'west','entry_id':dear})
        # Realized = sold × (1 − tax) × qty − bought × qty − transport × qty.
        self.feed.run_sold({'server':'west','entry_id':entry,'price':98000,'request_id':'sold-0001'},now=NOW)
        self.feed.run_sold({'server':'west','entry_id':entry,'price':98000,'request_id':'sold-0001'},now=NOW)
        with self.assertRaises(ValueError):
            self.feed.run_sold({'server':'west','entry_id':entry,'price':90000,'request_id':'sold-0002'},now=NOW)
        with self.assertRaises(ValueError):
            self.feed.run_remove({'server':'west','entry_id':entry})
        run=self.feed.run('west',NOW)
        self.assertEqual([e['entry_id'] for e in run['entries']],[entry])
        self.assertAlmostEqual(run['entries'][0]['realized_profit'],(98000*.96-72000)*2)
        self.assertAlmostEqual(run['totals']['realized'],44160)
        self.assertEqual(self.feed.state('west',NOW,auto=False)['run_unsold'],0)

    def test_removed_item_comes_back_unchanged_once_while_its_run_is_open(self):
        self.seed()
        first=self.buy('req-0001')['entry_id']
        second=self.buy('req-0002',price=80000,quantity=1)['entry_id']
        before=self.feed.run('west',NOW)['entries']
        self.feed.run_remove({'server':'west','entry_id':second},now=NOW)
        self.assertEqual([e['entry_id'] for e in self.feed.run('west',NOW)['entries']],[first])
        self.assertEqual(self.feed.run_restore({'server':'west','entry_id':second},now=NOW+5)['entry_id'],second)
        self.assertEqual(self.feed.run('west',NOW)['entries'],before)  # same id, price, time and place
        with self.assertRaises(ValueError):  # a second Undo adds nothing
            self.feed.run_restore({'server':'west','entry_id':second},now=NOW+6)
        self.feed.run_remove({'server':'west','entry_id':second},now=NOW+10)
        with self.assertRaises(ValueError):  # too late
            self.feed.run_restore({'server':'west','entry_id':second},now=NOW+10+RESTORE_WINDOW)
        # Removed, then the run is finished: the item does not come back into a closed run.
        self.feed.run_sold({'server':'west','entry_id':first,'price':98000,'request_id':'sold-0001'},now=NOW)
        third=self.buy('req-0003',quantity=1)['entry_id']
        self.feed.run_remove({'server':'west','entry_id':third},now=NOW+20)
        with patch.object(self.feed,'trigger',return_value={'started':False}):
            self.feed.run_finish({'server':'west'},now=NOW+30)
        with self.assertRaises(ValueError):
            self.feed.run_restore({'server':'west','entry_id':third},now=NOW+40)
        self.assertEqual(self.feed.run('west',NOW+40)['entries'],[])

    def test_finish_carries_unsold_items_and_forgets_old_black_market_orders(self):
        self.seed()
        self.feed.record_manual({'server':'west','item_id':ITEM,'quality':2,'city_id':BM_ID,'side':'bid',
                                 'price':150000},now=NOW-60)
        with patch.object(self.feed,'trigger'):
            self.store.ingest('west','marketorders.ingest',{'Orders':[self.bm_order(130000,ident=7)]},NOW-50)
        sold=self.buy('req-0001')['entry_id']
        kept=self.buy('req-0002',quantity=1)['entry_id']
        self.feed.run_sold({'server':'west','entry_id':sold,'price':98000,'request_id':'sold-0001'},now=NOW)
        self.feed.record_searches({'server':'west','city_id':'3005','entries':[{'item_id':ITEM,'quality':1,
                                                                                 'status':'skipped'}]},now=NOW)
        with patch.object(self.feed,'trigger',return_value={'started':True}) as trigger:
            result=self.feed.run_finish({'server':'west'},now=NOW+10)
        self.assertEqual((result['scan']['started'],trigger.call_count),(True,1))
        run=self.feed.run('west',NOW+20)
        # The sold item closed the run; the one still held moved to the new open run.
        self.assertEqual([e['entry_id'] for e in run['entries']],[kept])
        self.assertEqual(len(run['past_runs']),1)
        self.assertAlmostEqual(run['past_runs'][0]['realized'],(98000*.96-72000)*2)
        self.assertEqual(run['entries'][0]['warning'],
                         'No Black Market order seen since the reset: open the Black Market in Caerleon.')
        # Progress, fetch times and the cursor start over; old orders from every source are ignored,
        # city prices stay.
        self.assertEqual(self.feed.searches('west'),{})
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM bm_fetched").fetchone()[0],0)
        progress=self.feed.progress('west')
        self.assertEqual((progress['cursor'],progress['reset_at']),(0,NOW+10))
        with self.store.lock:
            quotes=self.feed._quotes('west',NOW+20,progress['reset_at'])
        self.assertFalse([k for k in quotes if k[2]==BM_ID])
        self.assertEqual(quotes[(ITEM,1,'3008','ask')][0]['price'],72000)
        self.assertEqual(self.feed.state('west',NOW+20,auto=False)['rows'],[])
        # Seen again after the reset: the order counts again.
        with patch.object(self.feed,'trigger'):
            self.store.ingest('west','marketorders.ingest',{'Orders':[self.bm_order(140000,ident=8)]},NOW+30)
        self.assertEqual(self.feed.run('west',NOW+40)['entries'][0]['order'],140000)
        # Finishing with nothing sold keeps the run open (nothing to close).
        with patch.object(self.feed,'trigger',return_value={'started':False,'reason':'Scanner is cooling down.'}):
            self.feed.run_finish({'server':'west'},now=NOW+50)
        run=self.feed.run('west',NOW+60)
        self.assertEqual(([e['entry_id'] for e in run['entries']],len(run['past_runs'])),([kept],1))

    def test_old_database_gains_the_reset_column(self):
        self.store.close()
        root=Path(self.temp.name)/'old'
        root.mkdir()
        import sqlite3
        db=sqlite3.connect(root/'albion_quant.sqlite3')
        db.execute('CREATE TABLE bm_progress(server TEXT PRIMARY KEY, cursor INTEGER NOT NULL DEFAULT 0,'
                   'last_attempt REAL,last_success REAL,retry_at REAL DEFAULT 0,error TEXT,'
                   'processed INTEGER DEFAULT 0,total INTEGER DEFAULT 0)')
        db.execute("INSERT INTO bm_progress(server,cursor) VALUES ('west',123)")
        db.commit();db.close()
        for _ in range(2):  # idempotent
            self.store=Store(root,self.meta)
            progress=self.store.black_market.progress('west')
            self.assertEqual((progress['cursor'],progress['reset_at']),(123,0))
            self.assertEqual(self.store.black_market.run('west')['entries'],[])
            self.store.close()
        self.store=Store(Path(self.temp.name)/'data',self.meta)

    def test_manual_quote_override_is_saved_and_persists(self):
        self.seed()
        self.feed.record_manual({'server':'west','item_id':ITEM,'quality':1,'city_id':'3008',
                                 'side':'ask','price':68000,'quantity':2}, now=NOW)
        result=self.feed.state('west',NOW,auto=False)
        candidate=next(r for r in result['rows'] if r['item_id']==ITEM)
        self.assertEqual(candidate['best_city']['ask'],68000)
        self.assertEqual(candidate['best_city']['source'],'checked manually')
        self.assertEqual(candidate['best_city']['known_depth'],2)

    def test_manual_quality_does_not_leak_to_other_quality(self):
        self.seed()
        self.feed.record_manual({'server':'west','item_id':ITEM,'quality':5,'city_id':'3008',
                                 'side':'ask','price':2},now=NOW)
        r=self.feed.state('west',NOW,auto=False)
        regular=next(x for x in r['rows'] if x['item_id']==ITEM and x['quality']==1)
        self.assertEqual(regular['best_city']['ask'],72000)

    def test_local_bm_capture_with_best_depth(self):
        self.seed()
        self.store.ingest('west','marketorders.ingest',{'Orders':[{
            'Id':8,'ItemTypeId':ITEM,'LocationId':'3003','QualityLevel':1,'EnchantmentLevel':0,
            'UnitPriceSilver':120000*10000,'Amount':3,'AuctionType':'request'}]}, NOW)
        result=self.feed.state('west',NOW,auto=False)
        row=next(r for r in result['rows'] if r['item_id']==ITEM)
        self.assertEqual(row['bm_bid'],120000)
        self.assertEqual(row['bm_depth'],3)
        self.assertEqual(row['bm_source'],'local')

    def test_bm_sell_side_ignored(self):
        result=self.store.ingest('west','marketorders.ingest',{'Orders':[{
            'Id':8,'ItemTypeId':ITEM,'LocationId':'3003','QualityLevel':1,
            'UnitPriceSilver':120000*10000,'Amount':3,'AuctionType':'offer'}]},NOW)
        self.assertEqual(result,0)

    @patch('siphoned.black_market.time.sleep',return_value=None)
    @patch('siphoned.black_market.fetch_json')
    def test_scanner_handles_batches_and_saves_original_date(self, fetch, sleepy):
        fetch.return_value=[fake_price('Black Market',100000,'bid'),fake_price('Martlock',72000,'ask')]
        self.feed._scan('west', [(ITEM,NAME,7,0)],0)
        result=self.feed.state('west',NOW,auto=False)
        self.assertEqual(len(result['rows']),1)
        self.assertEqual(result['rows'][0]['bm_bid'],100000)
        self.assertEqual(result['progress']['processed'],1)
        url=urlsplit(fetch.call_args[0][0])
        self.assertEqual(url.netloc+url.path,'west.albion-online-data.com/api/v2/stats/prices/'+ITEM+'.json')
        query=parse_qs(url.query)
        self.assertEqual(query['locations'],['Black Market,'+','.join(BUY_CITIES.values())])
        self.assertEqual(query['qualities'],['1,2,3,4,5'])

    @patch('siphoned.black_market.time.sleep', return_value=None)
    @patch('siphoned.black_market.fetch_json')
    def test_background_scan_and_cursor(self, fetch, sleepy):
        fetch.return_value=[fake_price('Black Market',100000,'bid')]
        result=self.feed.trigger('west', count=50, mode='next', now=NOW)
        self.assertTrue(result['started'])
        worker=self.feed._workers.get('west')
        if worker:worker.join(timeout=4)
        current=self.feed.progress('west')
        self.assertFalse(current['busy'])
        self.assertEqual(current['processed'],len(self.feed.catalog))
        self.assertEqual(current['cursor'],0)
        self.assertEqual(self.feed.state('west',NOW,auto=False)['rows'][0]['bm_bid'],100000)

    @patch('siphoned.black_market.time.sleep', return_value=None)
    @patch('siphoned.black_market.fetch_json')
    def test_failed_scan_preserves_earlier_quotes(self, fetch, sleepy):
        from siphoned.public_data import PublicAPIError
        self.seed()
        fetch.side_effect=PublicAPIError('API unavailable')
        self.feed._scan('west', self.feed.catalog, 0)
        result=self.feed.state('west',NOW,auto=False)
        self.assertTrue(result['rows'])
        self.assertIn('API unavailable',result['progress']['error'])
        self.assertGreater(result['progress']['retry_at'],0)

    @patch('siphoned.black_market.time.sleep', return_value=None)
    @patch('siphoned.black_market.fetch_json')
    def test_refresh_items_rechecks_only_requested_catalog_items(self, fetch, sleepy):
        stamp=dt.datetime.now(dt.timezone.utc).isoformat()
        fetch.return_value=[fake_price('Black Market',100000,'bid',stamp=stamp),
                            fake_price('Martlock',72000,'ask',stamp=stamp)]
        before=self.feed.progress('west')['cursor']
        result=self.feed.refresh_items('west',[ITEM,'T4_GONE',ITEM])
        self.assertEqual(result['items'],1)
        self.assertEqual(result['ignored'],1)
        self.assertEqual(result['batches'],1)
        self.assertEqual(result['quotes'],2)
        self.assertIsNotNone(result['fetched_at'])
        self.assertEqual(self.feed.progress('west')['cursor'],before)
        row=next(r for r in self.feed.state('west',time.time(),auto=False)['rows']
                 if r['item_id']==ITEM)
        self.assertEqual(row['bm_bid'],100000)
        url=urlsplit(fetch.call_args[0][0])
        self.assertEqual(url.netloc+url.path,'west.albion-online-data.com/api/v2/stats/prices/'+ITEM+'.json')
        self.assertEqual(parse_qs(url.query)['locations'],['Black Market,'+','.join(BUY_CITIES.values())])

    def test_opening_the_view_keeps_discovery_going(self):
        with patch.object(self.feed,'trigger') as trigger:
            self.feed.state('west',NOW)
            self.assertEqual(trigger.call_count,1)
            self.feed.state('west',NOW,auto=False)
            self.assertEqual(trigger.call_count,1)
            with self.store.lock:
                self.feed._update('west',last_attempt=NOW-AUTO_SCAN_INTERVAL+5)
            self.feed.state('west',NOW)
            self.assertEqual(trigger.call_count,1)
            self.feed.state('west',NOW+5)
            self.assertEqual(trigger.call_count,2)

    def test_search_progress_is_saved_per_server_and_city(self):
        feed=self.feed
        feed.record_searches({'server':'west','city_id':'3005','entries':[
            {'item_id':ITEM,'quality':1,'status':'checked'},
            {'item_id':'T8_ARMOR_LEATHER_SET1@2','quality':2,'status':'copied'},
            {'item_id':'T4_GONE','quality':None,'status':'skipped'}]},now=NOW)
        feed.record_searches({'server':'west','city_id':'3008','entries':[{'item_id':ITEM,'quality':None,'status':'skipped'}]},now=NOW)
        feed.record_searches({'server':'europe','city_id':'3005','entries':[{'item_id':ITEM,'quality':1,'status':'copied'}]},now=NOW)
        # Survives a restart (new port, new browser).
        self.store.close()
        self.store=Store(Path(self.temp.name)/'data',self.meta)
        feed=self.store.black_market
        west=feed.state('west',NOW,auto=False)['searches']
        self.assertEqual(set(west),{'3005','3008'})
        self.assertEqual(west['3005'][ITEM]['status'],'checked')
        self.assertEqual(west['3005']['T8_ARMOR_LEATHER_SET1@2']['quality'],2)
        self.assertNotIn('T4_GONE',west['3005'])
        self.assertGreater(west['3005']['T8_ARMOR_LEATHER_SET1@2']['at'],west['3005'][ITEM]['at'])
        self.assertIsNone(west['3008'][ITEM]['quality'])
        # Undo-style restore: None forgets an item; reset clears only that city.
        result=feed.record_searches({'server':'west','city_id':'3005','entries':[
            {'item_id':'T8_ARMOR_LEATHER_SET1@2','quality':None,'status':None},
            {'item_id':ITEM,'quality':1,'status':'copied'}]},now=NOW+1)
        self.assertEqual(result['searches']['3005'],{ITEM:{'quality':1,'status':'copied','at':NOW+1.000001}})
        result=feed.record_searches({'server':'west','city_id':'3005','reset':True})
        self.assertNotIn('3005',result['searches'])
        self.assertIn('3008',result['searches'])
        self.assertIn('3005',feed.searches('europe'))

    def test_search_progress_validation(self):
        good={'server':'west','city_id':'3005','entries':[{'item_id':ITEM,'quality':1,'status':'checked'}]}
        self.assertEqual(self.feed.record_searches(good)['ignored'],0)
        for bad in [dict(good,server='mars'),dict(good,city_id=BM_ID),dict(good,entries=[]),
                    dict(good,entries=[{'item_id':ITEM,'quality':True,'status':'checked'}]),
                    dict(good,entries=[{'item_id':ITEM,'quality':'1','status':'checked'}]),
                    dict(good,entries=[{'item_id':ITEM,'quality':1,'status':'bought'}]),
                    dict(good,entries=[{'item_id':ITEM,'quality':1,'status':'copied','at':NOW+3600}]),
                    dict(good,entries=[{'item_id':ITEM,'quality':1,'status':'copied','at':True}]),
                    dict(good,entries=[{'quality':1,'status':'checked'}]),[good]]:
            with self.assertRaises(ValueError):
                self.feed.record_searches(bad)

    def test_undo_with_original_time_keeps_the_later_copy_current(self):
        other='T8_ARMOR_LEATHER_SET1@2'
        save=lambda entries,now: self.feed.record_searches({'server':'west','city_id':'3005','entries':entries},now=now)
        save([{'item_id':ITEM,'quality':1,'status':'copied'}],NOW)
        save([{'item_id':other,'quality':2,'status':'copied'}],NOW+10)
        save([{'item_id':ITEM,'quality':1,'status':'checked'}],NOW+20)
        # Undo of "checked" puts the item back exactly as it was, including its copy time.
        result=save([{'item_id':ITEM,'quality':1,'status':'copied','at':NOW}],NOW+30)['searches']['3005']
        current=max((v['at'],k) for k,v in result.items() if v['status']=='copied')[1]
        self.assertEqual(current,other)
        self.assertEqual(result[ITEM],{'quality':1,'status':'copied','at':NOW})

    def test_settings_retain_on_reopen(self):
        self.feed.set_profile('west',{'max_age_hours':24,'buffer':.08})
        self.assertEqual(self.feed.profile('west')['buffer'],.08)
        self.assertEqual(self.feed.profile('east')['buffer'],.02)

    @patch('siphoned.black_market.time.sleep', return_value=None)
    @patch('siphoned.black_market.fetch_json', return_value=[])
    def test_http_state_settings_price_check_and_searches(self, fetch, sleepy):
        self.seed()
        httpd=make_server(self.store,0)
        import threading
        threading.Thread(target=httpd.serve_forever,daemon=True).start()
        base='http://127.0.0.1:'+str(httpd.server_port)
        def post(path, body):
            data=json.dumps(body).encode()
            return json.load(urlopen(Request(base+path,data=data,headers={'Content-Type':'application/json'}),timeout=5))
        try:
            state=json.load(urlopen(base+'/api/bm/state?server=west',timeout=5))
            self.assertTrue(state['rows'])
            self.assertIn('Black Market',urlopen(base,timeout=5).read().decode())
            profile=post('/api/bm/settings',{'server':'west','settings':{'min_profit':300}})
            self.assertEqual(profile['profile']['min_profit'],300)
            post('/api/bm/check',{'server':'west','item_id':ITEM,'quality':1,'city_id':'3008','price':40000})
            state=json.load(urlopen(base+'/api/bm/state?server=west',timeout=5))
            self.assertEqual(state['rows'][0]['best_city']['ask'],40000)
            saved=post('/api/bm/searches',{'server':'west','city_id':'3008',
                                           'entries':[{'item_id':ITEM,'quality':1,'status':'checked'}]})
            self.assertEqual(saved['searches']['3008'][ITEM]['status'],'checked')
            state=json.load(urlopen(base+'/api/bm/state?server=west',timeout=5))
            self.assertEqual(state['searches']['3008'][ITEM]['status'],'checked')
            with self.assertRaises(HTTPError) as caught:
                post('/api/bm/searches',{'server':'west','city_id':'3008','entries':[{'item_id':ITEM,'status':'x'}]})
            self.assertEqual(caught.exception.code,400)
            bought=post('/api/bm/run/purchase',{'server':'west','item_id':ITEM,'quality':1,'city_id':'3008',
                                                'price':40000,'quantity':1,'request_id':'http-0001'})
            run=json.load(urlopen(base+'/api/bm/run?server=west',timeout=5))
            self.assertEqual(run['entries'][0]['entry_id'],bought['entry_id'])
            post('/api/bm/run/sold',{'server':'west','entry_id':bought['entry_id'],'price':90000,'request_id':'http-0002'})
            with self.assertRaises(HTTPError) as caught:
                post('/api/bm/run/remove',{'server':'west','entry_id':bought['entry_id']})
            self.assertEqual(caught.exception.code,400)
        finally:
            httpd.shutdown();httpd.server_close()
            worker=self.feed._workers.get('west')
            if worker:worker.join(timeout=4)

if __name__=='__main__':unittest.main()
