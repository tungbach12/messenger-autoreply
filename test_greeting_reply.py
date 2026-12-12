"""Greetings get contextual inference rather than fixed answers."""
import json
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch
from reply_pipeline import generate_draft

Q='900000001'

class GreetingTests(IsolatedAsyncioTestCase):
    async def test_reply_mode_reaches_prompt(self):
        for mode,marker in [('bot','BOT voice'),('mimic','MIMIC style')]:
            class Process:
                returncode=0
                async def communicate(self,prompt):
                    payload=json.loads(prompt)
                    assert payload['reply_mode']==mode and marker in payload['instructions']
                    if mode=='mimic':
                        assert 'first person as chủ tài khoản' in payload['instructions']
                        assert 'not a required phrase' in payload['instructions']
                        assert 'Do not speak as chủ tài khoản' not in payload['instructions']
                    return json.dumps({'type':'result','exit_code':0,'text':'{"replies":["chưa chắc nha"]}'}).encode(),b''
            async def spawn(*args,**kwargs): return Process()
            with self.subTest(mode=mode),patch('reply_pipeline.asyncio.create_subprocess_exec',new=spawn):
                self.assertEqual(await generate_draft('generic',['tối đi cf ko'],delayed=True,reply_mode=mode),['chưa chắc nha'])

    async def test_quang_standalone_coffee_randomizes_cups_in_one_bubble(self):
        for text in ('☕', '☕️', '☕ ☕', ' cf '):
            for count in (1, 5):
                with self.subTest(text=text,count=count), patch('reply_pipeline.randint',return_value=count,create=True) as pick, patch('reply_pipeline.recall_style',return_value=None), patch('reply_pipeline.asyncio.create_subprocess_exec',side_effect=AssertionError('Coffee ping should not need model')):
                    self.assertEqual(await generate_draft(Q,[text],delayed=True),['☕'*count])
                    pick.assert_called_once_with(1,5)

    async def test_quang_does_not_echo_its_own_previous_auto_coffee(self):
        for prev in [('bot','☕☕'), ('owner','[bot] ☕')]:
            with patch('reply_pipeline.randint',side_effect=AssertionError('Do not continue the automatic loop')):
                self.assertEqual(await generate_draft(Q,['☕'],[prev],delayed=True),[])

    async def test_greetings_reach_model_and_respect_its_contextual_choice(self):
        for thread,text,out in [(Q,'lolo',['hú hú']),(Q,'lo lo',[]),(Q,'lô lô',['☕']),
                               ('generic','chủ tài khoản ơi',['Bạn cần nhắn gì cho chủ tài khoản?']),
                               ('generic','chủ tài khoản ơi',[])]:
            class Process:
                returncode=0
                async def communicate(self, prompt):
                    d=json.loads(prompt)
                    self.assert_prompt(d)
                    return json.dumps({'type':'result','exit_code':0,'text':json.dumps({'replies':out})}).encode(), b''
                def assert_prompt(self,d):
                    assert d['incoming']==[text],d
                    assert d['recent_conversation']==[['owner','tin trước']],d
            async def spawn(*args,**kwargs): return Process()
            with self.subTest(thread=thread,text=text,out=out), patch('reply_pipeline.asyncio.create_subprocess_exec',new=spawn), patch('reply_pipeline.recall_style',return_value=None), patch('reply_pipeline.recall_for_thread',return_value=[]), patch('reply_pipeline.recall_manual_style',return_value=None), patch('reply_pipeline.read_baseline_style',return_value=None):
                self.assertEqual(await generate_draft(thread,[text],[['owner','tin trước']],delayed=True),out)

if __name__=='__main__':main()
