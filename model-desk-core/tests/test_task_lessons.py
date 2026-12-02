"""Exercise the real project storage, reviewer and DSH prompt entry offline."""

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import delegation_policy
import dsh_worker
import model_registry as registry
import panel_server
import task_lessons
import watch_tasks
import workflow_assist


LESSON = {
    'keys': ['RATE_LIMIT', '可用候选被过滤'],
    'symptom': '工作台报告限流，任务没有切到候选。',
    'cause': '任务允许列表遗漏后备模型。',
    'fix': '先对比任务允许列表、任务绑定候选和被过滤原因。',
    'verification': '检查路由预览，再审计真实切换记录。',
    'scope': '仅适用于已保存账户候选的工作台任务。',
}


def answer(candidate=LESSON):
    return '阶段已验证\n```model-desk-lesson\n' + json.dumps(candidate, ensure_ascii=False) + '\n```'


class TaskLessonsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        registry_patch = patch.multiple(registry, HERE=root, REGISTRY=root / 'models.json', RUNS=root / 'runs')
        registry_patch.start()
        self.addCleanup(registry_patch.stop)
        self.project = root / 'project'
        self.other = root / 'other'
        for directory in (self.project, self.other):
            directory.mkdir()

    def task(self, task_id, project=None):
        project = str(project or self.project)
        run = registry.prepare_task_dir(task_id, project)
        task = registry.patch_task(
            run, id=task_id, title='测试任务', project=project, kind='edit', status='completed',
            engine='dsh', changed_files=['routing.py'], controller_finalization={'schema': 1, 'state': 'settled'},
            route={'requirements': {'acceptance': ['真实路由和结果正确']}},
            delegation={'schema': 1, 'mode': 'outcome', 'rework_count': 0})
        return run, task

    def approve(self, run, detail):
        delegation_policy.record_executor(run, {'completed': True, 'changed_files': ['routing.py']})
        return delegation_policy.accept(run, 'main', [{
            'id': 'c1', 'status': 'pass', 'evidence': [
                {'source': 'reviewer_inspection', 'detail': detail}]}])

    def test_accepted_and_endorsed_lesson_arrives_in_fresh_dsh_prompt(self):
        old, _ = self.task('original')
        task_lessons.save_candidate(old, task_lessons.extract(answer()))
        registry.patch_task(old, lesson_candidate=task_lessons.extract(answer()))
        pending = workflow_assist.delivery_packet(old.name, str(self.project))['lesson']
        self.assertEqual(pending['state'], 'pending_review')
        self.assertEqual(task_lessons.related(str(self.project), 'fresh', '遇到 RATE_LIMIT'), [])
        self.approve(old, pending['approval_marker'] + ' 已复核候选范围和换模记录')
        packet = workflow_assist.delivery_packet(old.name, str(self.project))
        self.assertEqual(packet['lesson']['state'], 'verified')
        rows = panel_server.public_tasks({'mode': 'project', 'project': str(self.project)})
        panel_row = next(row for row in rows if row['id'] == old.name)
        self.assertEqual(panel_row['lesson']['state'], 'verified')
        fresh, state = self.task('fresh')
        base = '这次遇到 RATE_LIMIT，请查原因。'
        (fresh / 'prompt.txt').write_text(base, encoding='utf-8')
        prompt, unchanged = dsh_worker.build_agent_prompt(fresh, state)
        self.assertEqual(unchanged, base)
        self.assertTrue(prompt.startswith(base))
        self.assertIn(LESSON['fix'], prompt)
        self.assertIn('"source_task": "original"', prompt)
        self.assertEqual(task_lessons.related(str(self.other), 'fresh', base), [])
        self.assertEqual(task_lessons.related(str(self.project), 'fresh', '处理 RATE_LIMIT_EXPIRED'), [])
        changed = {**LESSON, 'fix': '内容已修改，旧证据无法确认这一版本。'}
        task_lessons.save_candidate(old, task_lessons.extract(answer(changed)))
        self.assertEqual(task_lessons.related(str(self.project), 'fresh', base), [])

    def test_task_acceptance_alone_does_not_endorse_lesson(self):
        run, _ = self.task('accepted-only')
        task_lessons.save_candidate(run, task_lessons.extract(answer()))
        marker = task_lessons.projection(task_lessons.extract(answer()))['approval_marker']
        self.approve(run, '任务验收通过，尚未复核解法 ' + marker)
        packet = workflow_assist.delivery_packet(run.name, str(self.project))
        self.assertTrue(packet['acceptance']['trusted'])
        self.assertEqual(packet['lesson']['state'], 'pending_review')
        self.assertEqual(task_lessons.related(str(self.project), 'fresh', '调查 RATE_LIMIT'), [])

    def test_monitor_reports_candidate_once_at_stage_checkpoint(self):
        _, task = self.task('running')
        task.update(status='running', answer=answer(), controller_finalization={'schema': 1, 'state': 'pending'})
        monitor = watch_tasks.TaskMonitor('running')
        output = io.StringIO()
        with redirect_stdout(output):
            monitor.observe_panel(task, self.project, 0)
            monitor.observe_panel(task, self.project, 1)
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        lessons = [item['lesson'] for item in events if item.get('checkpoint') == 'lesson_pending_review']
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0]['state'], 'pending_review')

    def test_desktop_stream_extracts_a_split_note_without_forwarding_raw_text(self):
        stream = task_lessons.LiveCandidate()
        text = answer()
        frame = {'turn': 1, 'step': 2, 'attemptId': 'a'}
        self.assertIsNone(stream.consume({'chunks': [{**frame, 'text': text[:90]}]}))
        candidate = stream.consume({'chunks': [{**frame, 'text': text[90:]}]})
        self.assertEqual(candidate['fix'], LESSON['fix'])
        self.assertIsNone(stream.consume({'chunks': [{**frame, 'text': text}]}))
        stream = task_lessons.LiveCandidate()
        self.assertIsNone(stream.consume({'chunks': [{**frame, 'text': text[:90]}]}))
        self.assertIsNone(stream.consume({'textGap': True, 'chunks': [{**frame, 'text': text[90:]}]}))


if __name__ == '__main__':
    unittest.main()
