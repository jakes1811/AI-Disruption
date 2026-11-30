import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend.workflows.human_controller import start_disruption_workflow


class WorkflowProgressTests(unittest.TestCase):
    def test_streams_node_start_and_completion_without_emitting_task_data(self):
        task_events = [
            {"name": "detect", "input": {"raw_log": "private input"}},
            {"name": "detect", "result": {"severity": "CRITICAL"}},
            {"name": "triage", "input": {"raw_log": "private input"}},
            {"name": "triage", "result": {"fault": "classified"}},
            {"name": "human_gate", "input": {"plans": ["private plans"]}},
            {"name": "human_gate", "interrupts": [{"value": "private plans"}]},
        ]
        workflow_state = {"severity": "CRITICAL"}
        progress = []

        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            with patch("backend.workflows.human_controller.WORKFLOW") as workflow:
                workflow.stream.return_value = iter(task_events)
                workflow.get_state.return_value = SimpleNamespace(values=workflow_state)

                result = start_disruption_workflow(
                    "thread-1",
                    {"raw_log": "private input"},
                    lambda stage, status: progress.append((stage, status)),
                )

        self.assertIs(result, workflow_state)
        self.assertEqual(progress, [
            ("detect", "started"),
            ("detect", "completed"),
            ("triage", "started"),
            ("triage", "completed"),
        ])
        self.assertIn("[workflow] START | Disruption Detection Agent", logs.output[1])
        self.assertIn("[workflow] DONE  | Disruption Detection Agent", logs.output[2])
        self.assertIn("[workflow] START | Asset Triage Agent", logs.output[3])
        self.assertNotIn("private input", "\n".join(logs.output))
        workflow.stream.assert_called_once_with(
            {"raw_log": "private input"},
            config={"configurable": {"thread_id": "thread-1"}},
            stream_mode="tasks",
        )
        workflow.get_state.assert_called_once_with(
            {"configurable": {"thread_id": "thread-1"}}
        )


if __name__ == "__main__":
    unittest.main()
