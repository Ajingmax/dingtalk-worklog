import unittest,importlib.util,tempfile,json,sys
from pathlib import Path
S=Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0,str(S));import isg
class Portable(unittest.TestCase):
 def test_local_records_without_company_runtime(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp)/'Daily chatlog/个人工作';p.mkdir(parents=True);(p/'one.md').write_text('# Example\nchecklist delivered',encoding='utf-8')
   self.assertEqual(isg.records(Path(tmp),'personal','checklist',10)['hits_observed'],1)
 def test_help_routes(self):
  a=isg.parser().parse_args(['messages','--conversation','example']);self.assertEqual(a.conversation,'example')
 def test_read_only_commands(self):
  for route in ['recent','minutes']:
   a=isg.parser().parse_args([route]);cmd=isg.build_command({'dws':'dws','profile':'sample'},a)
   self.assertNotIn('consume',cmd);self.assertNotIn('send',cmd)
if __name__=='__main__':unittest.main()
