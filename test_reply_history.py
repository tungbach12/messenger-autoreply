import sqlite3
import unittest
from generic_inbox import InboxQueue, queue_key, waiting_rows
from reply_settings import Conflict, initialize
from reply_history import history_page, record_outcome

T='999000001'

class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:'); self.addCleanup(self.db.close)
        initialize(self.db); self.q=InboxQueue(self.db)
        self.q.observe({T:('initial',False)},10)
        self.q.observe({T:('current',True,'contact')},20)
        self.key=queue_key(*waiting_rows(self.db)[0][:3])
        self.visible={T:{'digest':'current','name':'Chat thử','preview':'Gặp ở đâu?'}}

    def test_cancel_visible_preview_and_requeue_once(self):
        self.q.change_pending(self.key,'cancel',now=21,visible=self.visible)
        row=history_page(self.db,now=22,visible=self.visible)['items'][0]
        self.assertEqual((row['state'],row['incoming'],row['can_retry']),('cancelled',['Gặp ở đâu?'],True))
        self.assertEqual(self.q.retry_cancelled(row['id'],visible=self.visible,now=23),{'action':'retry','due':23})
        with self.assertRaises(Conflict): self.q.retry_cancelled(row['id'],visible=self.visible,now=24)
        turn=self.q.observe({T:('current',False,'contact')},24)
        self.assertEqual(len(turn),1); self.assertTrue(self.q.claim(*turn[0],now=24))

    def test_cancelled_turn_cannot_override_new_inbound_or_manual_reply(self):
        self.q.change_pending(self.key,'cancel',now=21,visible=self.visible)
        row=history_page(self.db,now=22,visible=self.visible)['items'][0]
        self.q.observe({T:('manual',False,'owner')},23)
        with self.assertRaises(Conflict): self.q.retry_cancelled(row['id'],visible=self.visible,now=24)
        self.q.observe({T:('new inbound',True,'contact')},25)
        with self.assertRaises(Conflict): self.q.retry_cancelled(row['id'],visible=self.visible,now=26)
        self.assertEqual(len(waiting_rows(self.db)),1)

    def test_cursor_pages_and_attempted_reply_are_read_only(self):
        for i in range(12):
            record_outcome(self.db,T,'seen',20,{'state':'sent','name':'Chat thử','incoming':['OTP 123456'],'replies':[str(i)],'count':1},now=30+i)
        first=history_page(self.db,now=50)
        second=history_page(self.db,before=first['next'],now=50)
        self.assertEqual([len(first['items']),len(second['items'])],[10,2]); self.assertIsNone(second['next'])
        self.assertFalse(set(x['id'] for x in first['items']) & set(x['id'] for x in second['items']))
        row=first['items'][0]; self.assertNotIn('OTP 123456',str(row)); self.assertFalse(row['can_retry'])
        with self.assertRaises(Conflict): self.q.retry_cancelled(row['id'],visible=self.visible,now=50)

if __name__=='__main__': unittest.main()
