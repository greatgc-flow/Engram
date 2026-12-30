"""Workflow contracts for when release ZIP provenance is written."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[3]


class WorkflowAttestationScope(unittest.TestCase):
    def test_promotion_attestation_is_release_ref_only(self):
        workflow = (ROOT / '.github/workflows/sandbox-gate.yml').read_text(encoding='utf-8')
        promotion = re.search(r'^  promotion:\n(.*?)(?=^  \w[\w-]*:|\Z)', workflow, re.M | re.S).group(1)
        attestation = re.search(
            r'      - name: Attest verified release zip\n(.*?)(?=      - |\Z)', promotion, re.S
        ).group(1)
        self.assertRegex(
            attestation,
            r"(?m)^        if: github\.event_name != 'workflow_dispatch' \|\| startsWith\(github\.ref, 'refs/tags/'\) \|\| github\.ref == format\('refs/heads/\{0\}', github\.event\.repository\.default_branch\)$",
        )
        publish = re.search(
            r'      - name: Publish verified tag assets\n(.*?)(?=      - |\Z)', promotion, re.S
        ).group(1)
        self.assertRegex(publish, r"(?m)^        if: startsWith\(github\.ref, 'refs/tags/v'\)$")
        # If publish can run, the ref starts with refs/tags/v and therefore
        # also starts with refs/tags/. That makes the attestation condition's
        # second clause true for every event, including workflow_dispatch.
        self.assertIn("startsWith(github.ref, 'refs/tags/')", attestation)


if __name__ == '__main__':
    unittest.main()
