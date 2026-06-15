"""Phase 5: AI advisory layer — fakes only, no live API calls."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from impact_agent.ai import prompts
from impact_agent.ai.advisor import Advice, advise, parse_advice
from impact_agent.ai.context import assemble_change_context, is_redacted
from impact_agent.ai.provider import NullProvider
from impact_agent.config import AIConfig, ProjectConfig, ProjectInfo
from impact_agent.diff.engine import Change, ChangeKind, Severity
from impact_agent.linker.matcher import Impact

VALID_ADVICE = {
    "summary": "BillTo was renamed to Payee; consumers must update mappings.",
    "consumer_actions": [
        {"repo": "InvoiceService", "steps": ["Update field mapping", "Regenerate client"]}
    ],
    "migration_plan": [
        "Add Payee alongside BillTo (dual-write)",
        "Migrate consumers",
        "Remove BillTo in vNext",
    ],
    "test_cases": [
        "Deserialize provider sample payload in InvoiceService and assert Payee binds",
        "Round-trip a payment with Payee set",
        "Schema contract test on the consumer side",
    ],
    "confidence": "high",
}


class FakeProvider:
    """Returns queued responses in order; repeats the last one when exhausted."""

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str, max_tokens: int) -> str:
        self.calls.append((system, user))
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


def _change() -> Change:
    return Change(
        kind=ChangeKind.PROBABLE_RENAME,
        severity=Severity.BREAKING,
        contract_id="dto:Payments.Contracts.Invoice",
        detail="Invoice.BillTo probably renamed to Payee",
        old="BillTo",
        new="Payee",
    )


def _impact(repo: str = "InvoiceService") -> Impact:
    return Impact(
        change=_change(),
        repo=repo,
        consumed_id="dto:Payments.Contracts.Invoice",
        matched_by="dto:Payments.Contracts.Invoice",
        risk="HIGH",
    )


def test_advise_valid_json() -> None:
    provider = FakeProvider([json.dumps(VALID_ADVICE)])
    advice = advise(_change(), [_impact()], "{}", provider)
    assert advice is not None
    assert advice.confidence == "high"
    assert len(advice.migration_plan) == 3
    assert len(advice.test_cases) >= 3


def test_advise_strips_code_fences() -> None:
    provider = FakeProvider(["```json\n" + json.dumps(VALID_ADVICE) + "\n```"])
    advice = advise(_change(), [_impact()], "{}", provider)
    assert advice is not None


def test_advise_retries_once_on_invalid_json() -> None:
    provider = FakeProvider(["this is not json", json.dumps(VALID_ADVICE)])
    advice = advise(_change(), [_impact()], "{}", provider)
    assert advice is not None
    assert len(provider.calls) == 2
    assert "was not valid JSON" in provider.calls[1][1]


def test_advise_falls_back_after_two_failures() -> None:
    provider = FakeProvider(["nope", "still nope"])
    advice = advise(_change(), [_impact()], "{}", provider)
    assert advice is None  # silent fallback to static suggestions


def test_parse_advice_rejects_wrong_shape() -> None:
    assert parse_advice(json.dumps({"unexpected": True})) is None
    assert parse_advice("[]") is None


def test_advisor_prompt_key_clauses() -> None:
    p = prompts.ADVISOR_SYSTEM_PROMPT
    assert "senior engineer" in p
    assert "only JSON" in p
    assert "Do not invent file paths" in p
    assert "migration_plan" in p
    assert "confidence" in p


def test_rename_prompt_key_clauses() -> None:
    p = prompts.RENAME_SYSTEM_PROMPT
    assert "is_rename" in p
    assert "only JSON" in p
    assert "advisory" in p


def test_null_provider_raises() -> None:
    from impact_agent.ai.provider import AIDisabledError

    with pytest.raises(AIDisabledError):
        NullProvider().complete("s", "u", 100)


def test_context_consumer_cap() -> None:
    impacts = [_impact(f"Repo{i}") for i in range(14)]
    text = assemble_change_context(_change(), impacts, None)
    payload = json.loads(text)
    assert len(payload["consumers"]) == 11  # 10 + the "+N more" marker
    assert payload["consumers"][-1]["note"] == "+4 more consumers"


def test_context_contains_change_and_lock_entry_only() -> None:
    entry = {"id": "dto:Payments.Contracts.Invoice", "file": "src/Dtos/Invoice.cs"}
    text = assemble_change_context(_change(), [_impact()], entry)
    payload = json.loads(text)
    assert payload["contract"] == entry
    assert payload["change"]["old"] == "BillTo"
    assert "annotations" not in payload["change"]


def test_redact_paths_filtering() -> None:
    config = ProjectConfig(
        project=ProjectInfo(name="X"),
        ai=AIConfig(redact_paths=["src/Secret/**"]),
    )
    assert is_redacted("src/Secret/Internal.cs", config)
    assert not is_redacted("src/Dtos/Invoice.cs", config)


def test_rename_context_skips_redacted_file(tmp_path: Path) -> None:
    from impact_agent.ai.context import assemble_rename_context

    config = ProjectConfig(
        project=ProjectInfo(name="X"),
        ai=AIConfig(redact_paths=["src/Dtos/*"]),
    )
    result = assemble_rename_context(tmp_path, config, _change(), "src/Dtos/Invoice.cs")
    assert result is None


def test_diff_truncated_to_200_lines(tmp_path: Path) -> None:
    import git

    from impact_agent.gitio import diff_for_file

    repo = git.Repo.init(tmp_path)
    repo.config_writer().set_value("user", "name", "T").release()
    repo.config_writer().set_value("user", "email", "t@t").release()
    f = tmp_path / "big.cs"
    f.write_text("\n".join(f"// line {i}" for i in range(400)), encoding="utf-8")
    repo.index.add(["big.cs"])
    repo.index.commit("init")
    f.write_text("\n".join(f"// changed {i}" for i in range(400)), encoding="utf-8")

    hunk = diff_for_file(tmp_path, "big.cs", max_lines=200)
    assert hunk is not None
    lines = hunk.splitlines()
    assert len(lines) == 201
    assert "truncated at 200 lines" in lines[-1]


def test_severity_invariance_with_ai(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AI that rejects the rename and gives low confidence must not change exit codes."""
    from typer.testing import CliRunner

    from impact_agent.cli import app
    from tests.test_phase3_analyze import INVOICE_DTO_ID, _make_provider, _write_consumer

    payment = tmp_path / "payment-service"
    payment.mkdir()
    _write_consumer(tmp_path / "invoice-service", "InvoiceService", [INVOICE_DTO_ID])
    repo = _make_provider(payment, [{"name": "InvoiceService", "path": "../invoice-service"}])

    runner = CliRunner()
    monkeypatch.chdir(payment)
    assert runner.invoke(app, ["scan", "--full"]).exit_code == 0
    repo.index.add([".impact-agent/contracts"])
    repo.index.commit("chore: snapshot")

    dto = payment / "src" / "Dtos" / "InvoiceDto.cs"
    dto.write_text(dto.read_text(encoding="utf-8").replace("BillTo", "Payee"), encoding="utf-8")
    runner.invoke(app, ["update"])

    baseline_run = runner.invoke(app, ["analyze", "--output", "-"])

    rejection = json.dumps(
        {"is_rename": False, "rationale": "unrelated fields", "confidence": "low"}
    )
    low_advice = dict(VALID_ADVICE, confidence="low")
    fake = FakeProvider([rejection, json.dumps(low_advice)])

    import impact_agent.ai.provider as provider_mod

    monkeypatch.setattr(provider_mod, "get_provider", lambda config: fake)

    ai_run = runner.invoke(app, ["analyze", "--ai", "--output", "-"])
    assert ai_run.exit_code == baseline_run.exit_code == 2
    # deterministic sections unchanged: risk level still HIGH
    assert "HIGH" in ai_run.output


def test_advice_model_validation() -> None:
    advice = Advice.model_validate(VALID_ADVICE)
    assert advice.consumer_actions[0].repo == "InvoiceService"
