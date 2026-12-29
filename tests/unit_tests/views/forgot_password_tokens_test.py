# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
from types import SimpleNamespace

import pytest
from itsdangerous import BadSignature, URLSafeTimedSerializer

from superset.views.forgot_password.tokens import (
    generate_reset_token,
    load_reset_token,
    token_matches_user,
)

SECRET = "test-secret"  # noqa: S105


@pytest.fixture
def serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(SECRET, salt="forgot-password-salt")


def _user(**kwargs):
    data = {"id": 7, "email": "Ana@Example.com", "password": "scrypt:old-hash"}
    data.update(kwargs)
    return SimpleNamespace(**data)


def test_token_valid_for_untouched_password(serializer) -> None:
    user = _user()
    payload = load_reset_token(
        serializer, generate_reset_token(serializer, SECRET, user), max_age=3600
    )
    assert token_matches_user(payload, SECRET, user)


def test_token_dies_after_password_change(serializer) -> None:
    """Reuso: depois do primeiro reset o mesmo token não pode valer de novo."""
    user = _user()
    token = generate_reset_token(serializer, SECRET, user)
    payload = load_reset_token(serializer, token, max_age=3600)
    assert token_matches_user(payload, SECRET, user)

    user.password = "scrypt:new-hash"  # noqa: S105  efeito do primeiro reset
    payload = load_reset_token(serializer, token, max_age=3600)
    assert not token_matches_user(payload, SECRET, user)


def test_older_token_dies_when_newer_one_is_used(serializer) -> None:
    user = _user()
    old_token = generate_reset_token(serializer, SECRET, user)
    user.password = "scrypt:via-newer-token"  # noqa: S105
    assert not token_matches_user(
        load_reset_token(serializer, old_token, max_age=3600), SECRET, user
    )


def test_token_bound_to_user(serializer) -> None:
    token = generate_reset_token(serializer, SECRET, _user())
    payload = load_reset_token(serializer, token, max_age=3600)
    assert not token_matches_user(payload, SECRET, _user(id=8))
    assert not token_matches_user(payload, SECRET, _user(email="x@example.com"))
    assert not token_matches_user(payload, SECRET, None)


def test_email_case_insensitive(serializer) -> None:
    token = generate_reset_token(serializer, SECRET, _user())
    payload = load_reset_token(serializer, token, max_age=3600)
    assert token_matches_user(payload, SECRET, _user(email="ana@example.com"))


def test_user_without_password_hash(serializer) -> None:
    user = _user(password=None)
    payload = load_reset_token(
        serializer, generate_reset_token(serializer, SECRET, user), max_age=3600
    )
    assert token_matches_user(payload, SECRET, user)
    user.password = "scrypt:set-by-reset"  # noqa: S105
    assert not token_matches_user(payload, SECRET, user)


def test_legacy_email_only_token_rejected(serializer) -> None:
    legacy = serializer.dumps("ana@example.com")
    with pytest.raises(BadSignature):
        load_reset_token(serializer, legacy, max_age=3600)


def test_payload_does_not_expose_password_hash(serializer) -> None:
    user = _user(password="scrypt:very-distinctive-hash")  # noqa: S106
    token = generate_reset_token(serializer, SECRET, user)
    payload = serializer.loads(token)
    assert "very-distinctive-hash" not in payload["pwd"]
    assert "very-distinctive-hash" not in token


def test_tampered_token_rejected(serializer) -> None:
    token = generate_reset_token(serializer, SECRET, _user())
    with pytest.raises(BadSignature):
        load_reset_token(
            URLSafeTimedSerializer("other", salt="forgot-password-salt"),
            token,
            max_age=3600,
        )
