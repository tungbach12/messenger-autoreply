import sqlite3,unittest
from generic_inbox import InboxQueue,candidate,queue_key,waiting_rows
from reply_settings import Conflict,initialize,save
T='999000001'; Q='900000001'

class GenericTests(unittest.TestCase):
 def test_reply_now_overrides_hold_only_for_selected_waiting_turn(self):
  other='998000002'
  self.q.observe({T:('old',False),other:('old',False)},10)
  self.q.observe({T:('new',True),other:('new',True)},20)
  row=next(row for row in waiting_rows(self.db) if row[0]==T)
  key=queue_key(*row[:3])
  self.q.change_pending(key,'delay',900,now=21)
  with self.assertRaises(Conflict): self.q.change_pending(key,'reply_now',now=22,visible={T:{'digest':'stale'}})
  self.assertEqual(self.q.change_pending(key,'reply_now',now=22,visible={T:{'digest':'new'}}),{'action':'reply_now','due':22})
  self.assertEqual(self.q.change_pending(key,'reply_now',now=23)['due'],22)
  t,fp=self.q.observe({T:('new',False),other:('new',True)},22)[0]
  self.assertEqual(t,T)
  self.assertEqual(self.q.observe({T:('new',False),other:('new',True)},23),[(t,fp)])
  self.assertTrue(self.q.claim(t,fp,now=23))
  with self.assertRaises(Conflict): self.q.change_pending(key,'reply_now',now=24)
  self.assertEqual(self.q.observe({T:('new',False),other:('new',True)},24),[])

 def test_cancel_survives_seen_and_does_not_cancel_new_message_or_other_thread(self):
  other='998000002'
  self.q.observe({T:('old',False),other:('old',False)},10)
  self.q.observe({T:('same',True),other:('same',True)},20)
  t,fp,at,*_=next(row for row in waiting_rows(self.db) if row[0]==T)
  key=queue_key(t,fp,at)
  self.q.observe({T:('same',False),other:('same',True)},21)
  self.assertEqual(self.q.change_pending(key,'cancel',now=22),{'action':'cancel'})
  self.assertEqual([t for t,_ in self.q.observe({T:('same',False),other:('same',True)},3620)],[other])
  self.q.observe({T:('different',True)},3621)
  with self.assertRaises(Conflict): self.q.change_pending(key,'cancel',now=3622)
  self.assertEqual([t for t,_ in self.q.observe({T:('different',False)},7221)],[T])

 def test_hold_blocks_a_claim_selected_before_hold(self):
  self.q.observe({T:('old',False)},10); self.q.observe({T:('new',True)},20)
  t,fp=self.q.observe({T:('new',True)},3620)[0]
  self.db.execute('create table if not exists inbox_holds (thread text primary key, digest text not null, observed real not null, until real not null)')
  with self.db: self.db.execute('insert into inbox_holds values(?,?,?,?)',(t,'new',20,4520))
  self.assertFalse(self.q.claim(t,fp,now=3620))
  self.assertEqual(self.q.observe({T:('new',False)},4519),[])
  self.assertEqual([t for t,_ in self.q.observe({T:('new',False)},4520)],[T])

 def test_zero_delay_only_applies_to_fresh_activity(self):
  self.q.observe({T:('old',False)},10)
  self.q.observe({T:('pending',True)},20)
  save(self.db,'generic',True,0,'',expected_revision=0,unit='seconds')
  self.assertEqual(self.q.observe({T:('pending',True)},30),[])
  self.assertEqual([t for t,_ in self.q.observe({T:('fresh',True)},31)],[T])
 def test_second_precision(self):
  save(self.db,'generic',True,15,'',expected_revision=0,unit='seconds')
  self.q.observe({T:('old',False)},10)
  self.assertEqual(self.q.observe({T:('new',True)},20),[])
  self.assertEqual(self.q.observe({T:('new',True)},34),[])
  self.assertEqual([t for t,_ in self.q.observe({T:('new',True)},35)],[T])

 def setUp(self):
  self.db=sqlite3.connect(':memory:');self.addCleanup(self.db.close);initialize(self.db);self.q=InboxQueue(self.db)
 def test_candidate_does_not_cross_scope(self):
  root='https://www.facebook.com'
  self.assertEqual(candidate(root+'/messages/e2ee/t/'+T+'/'),T)
  for href in (root+'/messages/t/'+T+'/',root+'/messages/requests/',root+'/messages/e2ee/t/'+Q+'/',root+'/messages/e2ee/t/'+T+'/?a=1','https://example.net/messages/e2ee/t/'+T+'/'):
   self.assertIsNone(candidate(href))
 def test_no_backfill_then_new_unread_waits_and_is_claimed_once(self):
  self.assertEqual(self.q.observe({T:('old',True)},10),[])
  self.assertEqual(self.q.observe({T:('old',True)},5000),[])
  self.assertEqual(self.q.observe({T:('new',True)},5100),[])
  self.assertEqual(self.q.observe({T:('new',True)},8699),[])
  t,fp=self.q.observe({T:('new',True)},8700)[0]; self.assertTrue(self.q.claim(t,fp)); self.assertFalse(self.q.claim(t,fp))
  self.assertEqual(self.q.observe({T:('new',True)},9000),[])
 def test_seen_keeps_same_deadline_and_claim_once(self):
  self.q.observe({T:('old',False)},10);self.q.observe({T:('new',True)},20)
  self.assertEqual(self.q.observe({T:('new',False)},21),[])
  self.assertEqual(self.q.observe({T:('new',False)},3619),[])
  t,fp=self.q.observe({T:('new',False)},3620)[0]
  self.assertTrue(self.q.claim(t,fp))
  self.assertEqual(self.q.observe({T:('new',True)},5000),[])

 def test_owner_reply_cancels_and_pause_does_not_replay(self):
  self.q.observe({T:('old',False)},10);self.q.observe({T:('new',True)},20)
  self.assertEqual(self.q.observe({T:('my reply',False,'owner')},5000),[])
  save(self.db,'generic',False,60,'',expected_revision=0)
  self.q.observe({T:('paused',True)},5100)
  save(self.db,'generic',True,60,'',expected_revision=1)
  self.assertEqual(self.q.observe({T:('paused',True)},10000),[])

 def test_new_verified_inbound_already_read_restarts_wait(self):
  save(self.db,'generic',True,15,'',expected_revision=0,unit='seconds')
  self.q.observe({T:('old',False,'contact')},10)
  self.q.observe({T:('first',True,'contact')},20)
  self.assertEqual(self.q.observe({T:('second',False,'contact')},25),[])
  self.assertEqual(self.q.observe({T:('second',False,'contact')},39),[])
  self.assertEqual([t for t,_ in self.q.observe({T:('second',False,'contact')},40)],[T])

 def test_shorter_positive_delay_never_releases_old_batch_immediately(self):
  self.q.observe({T:('old',False)},10);self.q.observe({T:('new',True)},20)
  self.q.observe({T:('new',False)},30)
  save(self.db,'generic',True,15,'',expected_revision=0,unit='seconds')
  self.assertEqual(self.q.observe({T:('new',False)},100),[])
  self.assertEqual(self.q.observe({T:('new',False)},114),[])
  self.assertEqual([t for t,_ in self.q.observe({T:('new',False)},115)],[T])

 def test_longer_delay_preserves_elapsed_wait_after_seen(self):
  save(self.db,'generic',True,15,'',expected_revision=0,unit='seconds')
  self.q.observe({T:('old',False)},10)
  self.q.observe({T:('new',True)},20)
  save(self.db,'generic',True,60,'',expected_revision=1,unit='seconds')
  self.assertEqual(self.q.observe({T:('new',False)},35),[])
  self.assertEqual(self.q.observe({T:('new',False)},79),[])
  self.assertEqual([t for t,_ in self.q.observe({T:('new',False)},80)],[T])

 def test_rollout_does_not_enqueue_existing_seen_rows(self):
  self.q.observe({T:('old hash with clock',False)},10)
  rows={T:('new parser hash',False,'contact')}
  self.assertEqual(self.q.observe(rows,20,legacy={T:'legacy hash after clock changed'}),[])
  self.assertEqual(self.q.observe(rows,99999,legacy={T:'legacy hash now'}),[])
 def test_new_contact_not_in_first_snapshot_is_eligible(self):
  self.q.observe({T:('old',False)},10)
  other='998000002'
  self.assertEqual(self.q.observe({other:('first ping',True)},110),[])
  self.assertEqual(self.q.observe({other:('first ping',True)},3709),[])
  self.assertEqual([t for t,_ in self.q.observe({other:('first ping',True)},3710)],[other])
 def test_named_scope_waits_without_replaying_initial_unread(self):
  self.assertEqual(self.q.observe({Q:('old',True)},100,scope=Q),[])
  self.assertEqual(self.q.observe({Q:('old',True)},90000,scope=Q),[])
  self.assertEqual(self.q.observe({Q:('new',True)},90100,scope=Q),[])
  self.assertEqual(self.q.observe({Q:('new',True)},90100+86400-1,scope=Q),[])
  t,fp=self.q.observe({Q:('new',True)},90100+86400,scope=Q)[0]
  self.assertEqual(t,Q);self.assertTrue(self.q.claim(t,fp))
  self.assertEqual(self.q.observe({Q:('new',False)},999999,scope=Q),[])

if __name__=='__main__':unittest.main()
