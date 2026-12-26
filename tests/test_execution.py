from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sciric.contracts import SCHEMA, digest
from sciric.execution import request_authorization, run
from sciric.installer import maintenance


class HandoffTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.state = self.workspace / "state"
        self.source = self.workspace / "source.csv"
        self.source.write_text("batch,count\nA,1\n")
        self.request = dict(schema=SCHEMA, id="task", goal="Check the source",
                            module="eb", capability="editorial-editor",
                            inputs=[self.artifact(self.source, "source")],
                            acceptance=["Report the count"], permissions=[], limits={})
        self.route = dict(display=dict(module="eb", module_version="0.1.0",
                                       invocation="$editorial-board:editorial-editor"),
                          pin="native-pin", authorization=request_authorization(self.request))

    def artifact(self, path, name):
        return dict(schema=SCHEMA, id=name, kind="report", version="1.0.0",
                    sha256=digest(path), source="synthetic fixture", path=path.name, visibility="local")

    def invoke(self, request=None, route=None, **action):
        return run(self.state, request or self.request, route or self.route,
                   workspace=self.workspace, **action)

    def delivery(self, handoff, *, status="completed", outputs=(), evidence=("checked",), findings=()):
        return dict(handoff_id=handoff["handoff"]["handoff_id"], result=dict(
            schema=SCHEMA, id=self.request["id"], status=status, outputs=list(outputs),
            evidence=list(evidence), open_findings=list(findings), usage={"tokens": None}, resume=None,
        ))

    def test_concurrent_handoff_and_idempotent_receipt(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            routed = list(pool.map(lambda _: self.invoke(), range(4)))
        self.assertEqual([r["handoff"]["action"] for r in routed].count("execute"), 1)
        self.assertEqual(len({r["handoff"]["handoff_id"] for r in routed}), 1)
        self.assertEqual(routed[0]["result"]["status"], "pending")

        output = self.workspace / "review.txt"
        output.write_text("Batch A: 1\n")
        delivery = self.delivery(routed[0], outputs=[self.artifact(output, "review")])
        completed = self.invoke(delivery=delivery)
        self.assertEqual(completed["result"]["status"], "completed")
        self.assertNotIn("handoff", completed)
        self.assertEqual(self.invoke(delivery=delivery), completed)
        self.assertEqual(self.invoke(), completed)
        output.write_text("Stale")
        with self.assertRaisesRegex(ValueError, "has changed"):
            self.invoke(delivery=delivery)

    def test_resume_rejects_stale_ticket_and_pinned_route(self):
        original = self.invoke()
        active = self.invoke(resume=True)
        self.assertEqual(active["handoff"]["action"], "inspect")
        self.assertEqual(active["handoff"]["handoff_id"], original["handoff"]["handoff_id"])
        receipt = self.delivery(original, status="blocked", evidence=("Host review was deferred",))
        stored = self.invoke(delivery=receipt)
        self.assertEqual(stored["result"]["status"], "blocked")
        self.assertEqual(self.invoke(delivery=receipt), stored)
        with maintenance(self.state):
            pass   # The host parked the handoff.
        with ThreadPoolExecutor(max_workers=3) as pool:
            attempts = list(pool.map(lambda _: self.invoke(resume=True), range(3)))
        self.assertEqual(sorted(item["handoff"]["action"] for item in attempts), ["inspect", "inspect", "resume"])
        self.assertEqual(len({item["handoff"]["handoff_id"] for item in attempts}), 1)
        resumed = next(item for item in attempts if item["handoff"]["action"] == "resume")
        self.assertEqual(resumed["result"]["status"], "pending")
        with self.assertRaisesRegex(ValueError, "handoff is pending"), maintenance(self.state):
            self.fail("a resumed handoff entered maintenance")
        self.assertNotEqual(resumed["handoff"]["handoff_id"], original["handoff"]["handoff_id"])
        with self.assertRaisesRegex(ValueError, "stale"):
            self.invoke(delivery=self.delivery(original))
        with self.assertRaisesRegex(ValueError, "pinned route changed"):
            self.invoke(route=self.route | {"pin": "other"}, resume=True)
        self.source.write_text("modified input")
        with self.assertRaisesRegex(ValueError, "has changed"):
            self.invoke(resume=True)

    def test_repair_needs_current_finding_and_fresh_evidence(self):
        original = self.invoke()
        first_receipt = self.delivery(original, status="blocked", findings=("count", "source"))
        self.invoke(delivery=first_receipt)
        self.source.write_text("batch,count\nA,2\n")
        updated = self.request | {"inputs": [self.artifact(self.source, "source")]}
        with self.assertRaisesRegex(ValueError, "task request changed"):
            self.invoke(request=updated)
        with self.assertRaisesRegex(ValueError, "open finding"):
            self.invoke(request=updated, repair="unknown")
        handoff = self.invoke(request=updated, repair="count")
        self.assertEqual(handoff["handoff"]["action"], "repair")
        self.assertEqual(self.invoke(request=updated, repair="count")["handoff"]["action"], "inspect")
        with self.assertRaisesRegex(ValueError, "fresh verification"):
            self.invoke(request=updated, delivery=self.delivery(handoff, findings=("source",)))
        with self.assertRaisesRegex(ValueError, "explicit finding repair"):
            self.invoke(request=updated, delivery=self.delivery(handoff, evidence=("recomputed",)))
        with self.assertRaisesRegex(ValueError, "stale"):
            self.invoke(request=updated, delivery=first_receipt)
        repaired = self.delivery(handoff, status="pending", findings=("source",),
                                 evidence=("Verified batch A count is 2",))
        self.assertEqual(self.invoke(request=updated, delivery=repaired)["result"]["open_findings"],
                         ["source"])

    def test_result_rejects_wrong_id_routed_and_external_output(self):
        initial = self.invoke()
        with self.assertRaisesRegex(ValueError, "execution status"):
            self.invoke(delivery=self.delivery(initial, status="routed"))
        wrong = self.delivery(initial)
        wrong["result"]["id"] = "other"
        with self.assertRaisesRegex(ValueError, "must match"):
            self.invoke(delivery=wrong)
        with TemporaryDirectory() as sibling:
            outside = Path(sibling) / "private.txt"
            outside.write_text("outside")
            output = self.workspace / "link.txt"
            output.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "outside the workspace"):
                self.invoke(delivery=self.delivery(initial, outputs=[self.artifact(output, "out")]))
