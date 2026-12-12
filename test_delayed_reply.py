"""No live chat or credentials: exercise the real schedule with a controlled clock."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

s=importlib.util.spec_from_file_location('live',Path(__file__).with_name('messenger-autoreply.py'))
live=importlib.util.module_from_spec(s)
s.loader.exec_module(live)
Q='900000001'
K='900000002'
DAY=86400
BASE=[dict(sig='old1',role='contact'),dict(sig='old2',role='owner'),dict(sig='old3',role='contact')]

def msg(sig,role='contact'):
    return dict(sig=sig,role=role)

class DelayTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'test.db'
        self.ledger=live.Ledger(self.path)
        self.addCleanup(self.ledger.db.close)

    def schedule(self,thread,rows,at):
        return self.ledger.observe_delay(thread,rows,now=at)

    def test_restart_keeps_exact_24h_deadline(self):
        self.assertIsNone(self.schedule(Q,BASE,100))
        new=BASE+[msg('new')]
        self.assertIsNone(self.schedule(Q,new,101))
        self.assertIsNone(self.schedule(Q,new,101+DAY-1))
        self.ledger.db.close()
        self.ledger=live.Ledger(self.path)
        self.addCleanup(self.ledger.db.close)
        item=self.schedule(Q,new,101+DAY)
        self.assertEqual(item[1],1)
        self.assertTrue(self.ledger.claim(Q,item[0]))
        self.assertFalse(self.ledger.claim(Q,item[0]))

    def test_new_inbound_resets_timer_and_manual_reply_cancels(self):
        self.schedule(Q,BASE,100)
        new=BASE+[msg('new')]
        self.schedule(Q,new,101)
        new+=[msg('another')]
        self.assertIsNone(self.schedule(Q,new,200))
        self.assertIsNone(self.schedule(Q,new,101+DAY))
        item=self.schedule(Q,new,200+DAY)
        self.assertEqual(item[1],2)
        new+=[msg('manual','owner')]
        self.assertIsNone(self.schedule(Q,new,201+DAY))
        self.assertIsNone(self.schedule(Q,new,201+2*DAY))

    def test_threads_and_unproven_baselines_are_isolated(self):
        self.schedule(Q,BASE,100)
        self.schedule(Q,BASE+[msg('new')],110)
        self.assertIsNone(self.schedule(K,BASE+[msg('new')],200+DAY))
        broken=[msg('x'),msg('y'),msg('z')]
        self.assertIsNone(self.schedule(Q,broken,210+DAY))
        self.assertIsNone(self.schedule(Q,broken,220+2*DAY))

    def test_delayed_replies_skip_coffee_only_batches(self):
        self.assertFalse(live.delayed_text_warranted(['☕️','cf']))
        self.assertTrue(live.delayed_text_warranted(['☕️','cf'],profile=Q))
        self.assertFalse(live.delayed_text_warranted(['☕️','cf'],profile=K))
        self.assertFalse(live.coffee_ping(Q,['mai đi cf ko','☕']))
        self.assertFalse(live.coffee_ping(Q,['đừng rep','☕']))
        self.assertFalse(live.delayed_text_warranted([':))','🙁']))
        self.assertTrue(live.delayed_text_warranted(['mai họp mấy giờ v','☕️']))

    def test_one_hour_can_be_set_per_thread_and_survives_restart(self):
        from reply_settings import save, load
        save(self.ledger.db,Q,True,60,'ít trêu',expected_revision=0)
        self.assertEqual(load(self.ledger.db,Q)['minutes'],60)
        self.assertEqual(load(self.ledger.db,K)['minutes'],1440)
        self.schedule(Q,BASE,100)
        new=BASE+[msg('new')]
        self.schedule(Q,new,101)
        self.assertIsNone(self.schedule(Q,new,3700))
        self.assertEqual(self.schedule(Q,new,3701)[1],1)

    def test_setting_change_retimes_pending_and_pause_does_not_replay(self):
        from reply_settings import save
        self.schedule(Q,BASE,100)
        new=BASE+[msg('new')]
        self.schedule(Q,new,101)
        save(self.ledger.db,Q,True,60,'',expected_revision=0)
        self.assertIsNone(self.schedule(Q,new,8000))
        self.assertEqual(self.schedule(Q,new,11600)[1],1)
        save(self.ledger.db,Q,False,60,'',expected_revision=1)
        self.assertIsNone(self.schedule(Q,new+[msg('paused')],12000))
        save(self.ledger.db,Q,True,60,'',expected_revision=2)
        self.assertIsNone(self.schedule(Q,new+[msg('paused')],999999))

    def test_label_only_first_bubble(self):
        self.assertEqual(live.label_reply(['7h nha','quán cũ']),['[bot] 7h nha','quán cũ'])
        self.assertEqual(live.label_reply(['[Bot] 7h nha','[bot] quán cũ']),['[bot] 7h nha','quán cũ'])
        self.assertEqual(live.label_reply([]),[])
        self.assertEqual(live.label_reply(['[Bot] 7h nha','quán cũ'],enabled=False),['7h nha','quán cũ'])

if __name__=='__main__':
    unittest.main()
