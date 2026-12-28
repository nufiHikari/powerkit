import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from powerkit.cli import main
from powerkit.engine import rules
from powerkit.models import PowerRuleError
from powerkit.settings import Settings
from powerkit.web import create_app

SCOPE = dict(market="JS", participant_role="售电公司", product="电能量",
             point_type="统一结算点", granularity="60")
QUERY = dict(**SCOPE, delivery_date="2026-01-01")
RULE = dict(**SCOPE, valid_from="2026-01-01", valid_to="2027-01-01",
            document_url="https://example.org/test", clause="测试条款",
            verified_at="2026-01-01T08:00+08:00", rule_version="test-only")
URL = "/api/v1/rules/resolve"


class ProvincialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.client = TestClient(create_app(Settings(home=self.home)))
        self.addCleanup(self.client.close)

    def test_js_experimental_and_unknown_rejected(self):
        for market in ("JS", "GD"):
            response = self.client.post(URL, json=dict(QUERY, market=market))
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["error"]["code"], "RULE_UNVERIFIED")
        self.assertEqual(self.client.post(URL, json=dict(QUERY, verified=True)).status_code, 422)

    def test_cli_experimental(self):
        args = ["rule-check", "--json"]
        for key, value in QUERY.items():
            args.extend(["--" + key.replace("_", "-"), value])
        with patch.dict("os.environ", POWER_HOME=str(self.home)), redirect_stdout(StringIO()) as out:
            self.assertEqual(main(args), 3)
        self.assertEqual(json.loads(out.getvalue())["error"]["details"][0]["status"], "experimental")

    def test_all_fields_and_invalid_dates(self):
        self.assertEqual(len(rules.REQUIRED_RULE_FIELDS), 11)
        for field in rules.REQUIRED_RULE_FIELDS:
            with self.subTest(field=field), self.assertRaises(PowerRuleError):
                rules.validate_provincial_rule(dict(RULE, **{field: " "}))
        for change in [dict(valid_to=RULE["valid_from"]), dict(valid_from="2026-02-30"),
                       dict(verified_at="2026-01-01"), dict(document_url="invalid")]:
            with self.assertRaises(PowerRuleError):
                rules.validate_provincial_rule(dict(RULE, **change))

    def test_isolated_test_registry_and_overlap(self):
        plugin = SimpleNamespace(STATUS="verified", VERIFIED_RULES=[RULE])
        with patch.dict(rules.PLUGINS, JS=plugin):
            self.assertEqual(self.client.post(URL, json=QUERY).json(), RULE)
            for change in [dict(delivery_date="2027-01-01"), dict(delivery_date="2026-02-30"),
                           dict(point_type="节点"), dict(granularity="15"), dict(product="其他"),
                           dict(participant_role="发电公司")]:
                response = self.client.post(URL, json=dict(QUERY, **change))
                self.assertEqual(response.status_code, 409)
            plugin.VERIFIED_RULES.append(dict(RULE, rule_version="overlap"))
            self.assertEqual(self.client.post(URL, json=QUERY).status_code, 409)
