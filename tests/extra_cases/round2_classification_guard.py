"""隔离执行真实写作函数，到模型边界即停止，验证分类依赖与显式模板。"""
import ast
import asyncio
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import unittest

from app.services.llm import LLMSafetyEmpty

ROOT = Path(__file__).resolve().parents[2]
TREE = ast.parse((ROOT / 'server/app/api/shared.py').read_text())
FUNCTION = next(node for node in TREE.body if isinstance(node, ast.AsyncFunctionDef) and node.name == '_generate_analysis')
CODE = compile(ast.Module(body=[FUNCTION], type_ignores=[]), 'shared.py', 'exec')

class PromptReached(Exception):
    pass

class ClassificationGuardTest(unittest.TestCase):
    def run_case(self, rows, template=None, missing=False, stale=False):
        records = iter(rows)
        calls = []
        class Database:
            def execute(self, sql, args):
                if 'FROM prompt_templates' in sql:
                    return SimpleNamespace(fetchone=lambda: template)
                assert 'FROM video_classifications' in sql, sql
                return SimpleNamespace(fetchone=lambda: next(records))
        @contextmanager
        def database():
            yield Database()
        def compose(conn, classification_id, save):
            calls.append(classification_id)
            if missing or stale:
                raise ValueError('missing published skeleton' if missing else 'classification is no longer current')
            return dict(final_prompt='TYPED', analysis_type_name='科普讲解', composition_id=42,
                        final_hash='hash', analysis_type_id='science_explanation')
        async def capture(prompt, task):
            raise PromptReached(prompt)
        env = dict(Any=object, get_db=database, append_job_log=lambda *args: None,
                   prompt_composer=SimpleNamespace(compose_typed_writing=compose, WRITING_PROTOCOL_VERSION='test'),
                   logger=SimpleNamespace(warning=lambda *args: None),
                   build_analysis_prompt=lambda **kwargs: 'SELECTED', chat_completion=capture,
                   LLMSafetyEmpty=LLMSafetyEmpty,
                   time=SimpleNamespace(perf_counter=lambda: 0))
        exec(CODE, env)
        try:
            result = asyncio.run(env['_generate_analysis'](203, {}, '', template_id='custom' if template else None))
            return result['reason'], calls
        except PromptReached as exc:
            return str(exc), calls

    def test_missing_classification_stops(self):
        self.assertEqual(self.run_case([None]), ('no_current_classification', []))

    def test_classification_disappears_before_composition(self):
        self.assertEqual(self.run_case([{'knowledge_status':'knowledge'}, None]), ('no_current_classification', []))

    def test_missing_type_skeleton_stops(self):
        self.assertEqual(self.run_case([{'knowledge_status':'knowledge'}, {'id':89}], missing=True), ('classification_ground_missing', [89]))

    def test_stale_classification_stops(self):
        self.assertEqual(self.run_case([{'knowledge_status':'knowledge'}, {'id':89}], stale=True), ('classification_ground_missing', [89]))

    def test_typed_prompt_reaches_model_without_legacy_preflight(self):
        self.assertEqual(self.run_case([{'knowledge_status':'knowledge'}, {'id':89}]), ('TYPED', [89]))

    def test_nonknowledge_stops(self):
        self.assertEqual(self.run_case([{'knowledge_status':'non_knowledge'}]), ('not_recommended', []))

    def test_explicit_template_keeps_selected_path(self):
        template=dict(id='custom', video_type='科普讲解', parent_category=None, prompt_text='custom', is_default=0)
        self.assertEqual(self.run_case([], template=template), ('SELECTED', []))

if __name__ == '__main__':
    unittest.main()
