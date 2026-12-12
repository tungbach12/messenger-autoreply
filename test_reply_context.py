"""Synthetic conversation regression tests; no browser or Messenger sends."""
import importlib.util
import json
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('watcher', Path(__file__).with_name('messenger-autoreply.py'))
watcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watcher)


def row(role, text):
    return {'role': role, 'text': text}


class ContextTests(IsolatedAsyncioTestCase):
    async def test_named_drafter_uses_same_window_and_distinguishes_bot(self):
        rows=[row('owner',str(i)) for i in range(62)]+[row('owner','[bot] lịch cũ'),row('contact','chốt chưa')]
        async def draft(profile,batch,context,**kwargs):
            self.assertEqual(len(context),60)
            self.assertEqual(context[0],('owner','3'))
            self.assertEqual(context[-1],('bot','[bot] lịch cũ'))
            return ['chốt r']
        with patch.object(watcher,'generate_draft',new=draft):
            self.assertEqual(await watcher.draft_with_context('900000001',rows,1,['chốt chưa'],{'style':''}),['chốt r'])
    def test_context_can_include_an_answer_40_bubbles_back(self):
        rows=[row('owner',str(i)) for i in range(62)]+[row('contact','vẫn giờ đó đúng không?')]
        self.assertEqual(len(watcher.recent_reply_context(rows,1,limit=40)),40)
        self.assertEqual(watcher.recent_reply_context(rows,1,limit=40)[0],('owner','22'))

    def test_merge_older_window_only_when_overlap_is_proven(self):
        make=lambda letters:[{'sig':c} for c in letters]
        self.assertEqual(watcher.merge_older_context(make('abcd'),make('cdef')),make('abcdef'))
        self.assertIsNone(watcher.merge_older_context(make('xy'),make('cdef')))
        self.assertIsNone(watcher.merge_older_context(make('xxc'),make('cdef')))

    def test_context_keeps_order_and_excludes_pending_or_sensitive_text(self):
        rows = [row('owner', 'mốc cũ')]*5 + [row('unknown','unknown'), row('contact','hẹn thứ sáu'),
            row('owner','đã chốt 17h30'), row('contact','OTP 123456'),row('contact','Cái giờ đó vẫn đúng không?')]
        self.assertEqual(watcher.recent_reply_context(rows,1),
                         [('owner','mốc cũ')]*5+[('contact','hẹn thứ sáu'),('owner','đã chốt 17h30')])
        self.assertEqual(watcher.recent_reply_context(rows,0),[])
        self.assertEqual(watcher.recent_reply_context(rows,len(rows)),[])

    async def test_generic_draft_receives_prior_turn_and_no_personal_memory(self):
        before = [row('owner','đã chốt 17h30')] + [row('contact',f'tin trước {i}') for i in range(59)]
        rows = [row('contact','ngoài cửa sổ')] + before + [row('contact','vẫn giờ đó đúng không?')]
        class ModelProcess:
            returncode=0
            async def communicate(self,prompt):
                data=json.loads(prompt)
                expected=[[r['role'],r['text']] for r in before]
                assert data['recent_conversation']==expected,data['recent_conversation']
                assert data['incoming']==['vẫn giờ đó đúng không?']
                assert not data['owner_confirmed_context'] and data['verified_thread_style'] is None
                assert 'most recent relevant correction' in data['instructions']
                e={'type':'result','exit_code':0,'text':json.dumps({'replies':['17h30 như đã hẹn.']})}
                return json.dumps(e).encode(),b''
        async def spawn(*args,**kwargs):
            assert args[2]=='messengerreply',args[:3]
            return ModelProcess()
        with patch('reply_pipeline.asyncio.create_subprocess_exec',new=spawn):
            result=await watcher.draft_generic(rows,1,['vẫn giờ đó đúng không?'],{'style':''})
        self.assertEqual(result,['17h30 như đã hẹn.'])

    async def test_time_labels_follow_filtered_context_and_current_message(self):
        rows=[{**row('owner','Chiều nay hẹn ở trường'), 'time_label':'Mon 09:00'},
              {**row('contact','OTP 123456'), 'time_label':'Mon 09:03'},
              {**row('contact','Hôm nay có lên không?'), 'time_label':'Fri 10:00'}]
        async def draft(profile,batch,context,**kwargs):
            self.assertEqual(context,[('owner','Chiều nay hẹn ở trường')])
            self.assertEqual(kwargs['conversation_times'],['Mon 09:00'])
            self.assertEqual(kwargs['incoming_time'],'Fri 10:00')
            return []
        with patch.object(watcher,'generate_draft',new=draft):
            await watcher.draft_with_context('generic',rows,1,[rows[-1]['text']],{'style':''})

if __name__=='__main__':main()
