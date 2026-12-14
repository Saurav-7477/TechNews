import json
import logging

from hub.core.logging import configure_logging


def test_json_logs_include_extra_fields(capsys):
    configure_logging("INFO", json_output=True)
    logging.getLogger("hub.test").info("run finished", extra={"fetched": 12, "cost_usd": 0.5})
    line = json.loads(capsys.readouterr().out.strip())
    assert line["msg"] == "run finished"
    assert line["level"] == "INFO"
    assert line["fetched"] == 12
    assert line["cost_usd"] == 0.5
