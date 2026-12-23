"""Isolated HTTP regression tests. Uses temporary state; never mutates demo records."""
import os, json, threading, unittest, urllib.request, urllib.error, http.cookiejar
os.environ.pop('CHRONEXUS_ALLOW_KNOWLEDGE_LLM', None)
os.environ.pop('DEEPSEEK_API_KEY', None)
import server

class PlatformTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http=server.ThreadingHTTPServer(('127.0.0.1',0),server.H)
        threading.Thread(target=cls.http.serve_forever,daemon=True).start()
        cls.base='http://127.0.0.1:'+str(cls.http.server_port)
        cls.client=urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        cls.req('/api/login',{'username':server.USER,'password':server.PASS})
        cls.pid=server.HUB.rows()[0]['patient_id']
    @classmethod
    def req(cls,path,data=None):
        r=urllib.request.Request(cls.base+path,data=json.dumps(data).encode() if data is not None else None,headers={'Content-Type':'application/json'})
        with cls.client.open(r,timeout=30) as resp:return json.load(resp)
    @classmethod
    def tearDownClass(cls):cls.http.shutdown();cls.http.server_close()
    def test_synthetic_only(self):
        rows = server.HUB.rows()
        self.assertEqual(len(rows), 1000)
        self.assertTrue(all(row['name'].startswith('合成样本 ') for row in rows))
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.req('/api/nephro/dash')
        self.assertEqual(error.exception.code, 404)

    def test_read_routes(self):
        for path in ['/api/health','/api/dashboard','/api/patients','/api/diseases','/api/followup','/api/followup/workflow','/api/knowledge/graph','/api/knowledge/cats','/api/quality/insight','/api/research/survey','/api/stats','/api/ai/screen','/api/unmet','/api/notifications','/api/question','/api/dishes']:
            with self.subTest(path=path):self.assertTrue(self.req(path)['ok'])
    def test_workbench_asset_preserves_routes(self):
        with self.client.open(self.base+'/', timeout=30) as page:
            self.assertIn('<script src="/assets/workbench.js">', page.read().decode('utf-8'))
        with self.client.open(self.base+'/assets/workbench.js',timeout=30) as resp:
            script=resp.read().decode('utf-8')
        for route in ('patient','special','followup','kgraph','ai','care','research','quality'):
            with self.subTest(route=route):self.assertIn("['"+route+"'",script)
        for feature in ('wbPatientForm','wbAsk','今日待办','优先核对记录'):
            with self.subTest(feature=feature):self.assertIn(feature,script)
    def test_patient(self):self.assertTrue(self.req('/api/patient/'+self.pid)['ok'])
    def test_quality(self):
        d=self.req('/api/quality/insight')['result'];self.assertEqual(d['sample_size'],len(server.HUB.patients));self.assertEqual(d['mode'],'computed')
    def test_record_persist(self):
        r=self.req('/api/record/save',{'patient_id':self.pid,'S':'隔离回归测试'})['result']['record']
        self.assertEqual(server.STORE.all_items('records')[r['id']]['S'],'隔离回归测试')
    def test_question_fraction(self):
        d=self.req('/api/question/submit',{'patient_id':self.pid,'question':'Q01','answers':[{'code':'P001','score':0.5},{'code':'P002','score':0}]})['result']['record']
        self.assertEqual(d['score'],0.5);self.assertIn(d['id'],server.STORE.all_items('answers'))
        stats=self.req('/api/research/survey')['result'];self.assertEqual(stats['by_question'][0]['pass_rate'],25.0)
    def test_invalid_patient(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:self.req('/api/record/save',{'patient_id':'NOT_A_PATIENT'})
        self.assertEqual(cm.exception.code,400)
    def test_workflow(self):
        d=self.req('/api/followup/plan',{'patient_id':self.pid})['result'];self.assertEqual(d['status'],'draft')
        with self.assertRaises(urllib.error.HTTPError) as cm:self.req('/api/followup/complete',{'id':d['id'],'feedback':'x'})
        self.assertEqual(cm.exception.code,409)
        self.req('/api/followup/review',{'id':d['id'],'decision':'approved','note':'模拟'})
        r=self.req('/api/followup/complete',{'id':d['id'],'feedback':'隔离测试完成'})['result']
        self.assertEqual(r['status'],'completed');self.assertEqual(len(r['audit']),3)
    def test_llm_patient_default_off(self):self.assertIsNone(server._ai_summary(server.HUB.by_id(self.pid)))
    def test_patient_prompts_are_review_only(self):
        d=self.req('/api/ai/patient?pid='+self.pid)['result']
        self.assertIn('不构成诊断',d['disclaimer'])
        joined=' '.join(item['act'] for item in d['items'])
        for phrase in ('建议启动','与医生讨论启动','遵医嘱用他汀'):
            self.assertNotIn(phrase,joined)
    def test_no_evidence_refusal(self):self.assertEqual(server.llm_answer('zzzz-no-evidence')['mode'],'abstain')
    def test_knowledge_defaults_to_local_evidence(self):self.assertEqual(server.llm_answer('ASCVD 风险')['mode'],'knowledge')
    def test_sessions(self):self.assertTrue(server.verify(server.issue(server.USER)));self.assertFalse(server.verify('forged'))
    def test_recipe_server_total(self):
        self.req('/api/recipe/save',{'patient_id':self.pid,'items':[{'dish':'测试','kcal':10}],'total_kcal':999})
        self.assertEqual(server.STORE.all_items('recipes')[self.pid]['total_kcal'],10)
    def test_anonymous_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:urllib.request.build_opener(urllib.request.ProxyHandler({})).open(self.base+'/api/patients')
        self.assertEqual(cm.exception.code,401)

if __name__=='__main__':unittest.main(verbosity=2)
