"""Property-based tests for project specs and their stable hash.

Spec behavior that must hold for *every* valid document (not only the fixtures
in ``test_spec_loader.py``): YAML round-trips preserve the canonical hash, the
hash is order-independent, unknown fields are rejected, secret-looking keys are
rejected wherever they appear, and numeric limits stay positive.
"""

from __future__ import annotations

import hashlib
import random

import pytest
import yaml
from hypothesis import assume, given
from hypothesis import strategies as st

from devsandbox.common.errors import SpecError
from devsandbox.common.types import CheckSpec, ProjectMode, RepoSource
from devsandbox.spec.models import (
    AgentSpec,
    ConstraintsSpec,
    LimitsSpec,
    ProjectSpec,
    ValidationSpec,
    load_spec,
)

_TEXT = st.text(alphabet=st.characters(blacklist_categories=("Cs", "Cc")), max_size=60)
_WORD = st.text(
    alphabet=st.characters(blacklist_categories=("Cs", "Cc")),
    min_size=1,
    max_size=30,
)
_PATH = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-/",
    min_size=1,
    max_size=40,
)
_TOKEN = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _./-",
    min_size=1,
    max_size=40,
).filter(lambda value: bool(value.strip()))
_SECRET_KEYS = [
    "api_key",
    "api-key",
    "apikey",
    "token",
    "tokens",
    "password",
    "pass",
    "passwd",
    "pwd",
    "secret",
    "client_secret",
    "auth",
]


def _checks() -> st.SearchStrategy[CheckSpec]:
    return st.builds(
        CheckSpec,
        name=_TOKEN,
        run=_TOKEN,
        timeout_seconds=st.integers(min_value=1, max_value=10_000),
        kind=st.sampled_from(["test", "lint", "build", "setup", "other"]),
    )


def _limits() -> st.SearchStrategy[LimitsSpec]:
    return st.builds(
        LimitsSpec,
        max_retries=st.integers(min_value=0, max_value=10),
        task_timeout_seconds=st.integers(min_value=1, max_value=100_000),
        max_concurrency=st.one_of(st.none(), st.integers(min_value=1, max_value=16)),
    )


@st.composite
def _specs(draw: st.DrawFn) -> ProjectSpec:
    reasons = st.lists(_TEXT, max_size=4)
    return ProjectSpec(
        name=draw(_WORD),
        description=draw(_TEXT),
        mode=draw(st.sampled_from(list(ProjectMode))),
        repo=RepoSource(path=draw(_PATH)),
        goals=draw(reasons),
        requirements=draw(reasons),
        constraints=ConstraintsSpec(
            languages=draw(st.lists(_WORD, max_size=3)),
            restricted_paths=draw(st.lists(_PATH, max_size=3)),
        ),
        validation=ValidationSpec(commands=draw(st.lists(_checks(), max_size=3))),
        limits=draw(_limits()),
        agent=AgentSpec(runtime=draw(_WORD), model=draw(st.one_of(st.none(), _WORD))),
    )


def _yaml(spec: ProjectSpec) -> str:
    return yaml.safe_dump(spec.model_dump(mode="json"), sort_keys=False, allow_unicode=True)


@given(_specs())
def test_yaml_round_trip_preserves_canonical_json_and_hash(spec: ProjectSpec) -> None:
    loaded = load_spec(_yaml(spec))

    assert loaded == spec
    assert loaded.canonical_json == spec.canonical_json
    assert loaded.spec_hash == spec.spec_hash


@given(_specs(), st.integers(min_value=0, max_value=2**32))
def test_spec_hash_depends_on_content_not_mapping_order(spec: ProjectSpec, seed: int) -> None:
    data = spec.model_dump(mode="json")
    items = list(data.items())
    random.Random(seed).shuffle(items)

    reordered = load_spec(yaml.safe_dump(dict(items), sort_keys=False))

    assert reordered.spec_hash == spec.spec_hash
    assert reordered.spec_hash == hashlib.sha256(reordered.canonical_json.encode()).hexdigest()


@given(_specs(), st.text(min_size=1, max_size=20))
def test_unknown_top_level_field_is_rejected(spec: ProjectSpec, extra: str) -> None:
    assume(extra not in type(spec).model_fields)
    data = spec.model_dump(mode="json")
    data[extra] = "unexpected"

    with pytest.raises(SpecError, match="invalid project spec"):
        load_spec(yaml.safe_dump(data, sort_keys=False))


@given(_specs(), st.sampled_from(_SECRET_KEYS), st.text(min_size=1, max_size=20))
def test_secret_looking_env_key_is_rejected_anywhere(
    spec: ProjectSpec, secret_key: str, value: str
) -> None:
    assume(spec.validation.commands)
    data = spec.model_dump(mode="json")
    # ``env`` is a free-form map on a check: an inline credential here would
    # otherwise reach the validator container and the stored report.
    data["validation"]["commands"][0]["env"] = {secret_key.upper(): value}

    with pytest.raises(SpecError, match="secret"):
        load_spec(yaml.safe_dump(data, sort_keys=False))


@given(_specs(), st.text(min_size=1, max_size=20))
def test_secret_ref_keys_are_allowed(spec: ProjectSpec, value: str) -> None:
    assume(spec.validation.commands)
    data = spec.model_dump(mode="json")
    data["validation"]["commands"][0]["env"] = {"token_ref": value}

    loaded = load_spec(yaml.safe_dump(data, sort_keys=False))

    assert loaded.validation.commands[0].env == {"token_ref": value}


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("max_retries", -1),
        ("task_timeout_seconds", 0),
        ("task_timeout_seconds", -10),
        ("max_concurrency", 0),
        ("max_concurrency", -1),
    ],
)
def test_non_positive_limits_are_rejected(field: str, bad_value: int) -> None:
    with pytest.raises(SpecError, match="invalid project spec"):
        load_spec(f"name: demo\nrepo:\n  path: /tmp/demo\nlimits:\n  {field}: {bad_value}\n")


@given(st.one_of(st.integers(), st.text(), st.lists(st.text()), st.none()))
def test_non_mapping_yaml_is_a_typed_spec_error(value: object) -> None:
    with pytest.raises(SpecError, match="YAML mapping"):
        load_spec(yaml.safe_dump(value))


@given(st.text(min_size=0, max_size=20))
def test_invalid_yaml_is_a_typed_spec_error(garbage: str) -> None:
    # An unclosed flow sequence cannot be valid YAML; removing ``]`` keeps it
    # unclosed no matter what the generated text contains.
    text = "key: [" + garbage.replace("]", "")

    with pytest.raises(SpecError, match="failed to parse"):
        load_spec(text)
