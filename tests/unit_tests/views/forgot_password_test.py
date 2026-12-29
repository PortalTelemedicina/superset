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
# pylint: disable=redefined-outer-name
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.views.forgot_password import api as fp_api

REQUEST_URL = "/api/v1/forgot-password/request"
RESET_URL = "/api/v1/forgot-password/reset"

pytestmark = pytest.mark.parametrize(
    "app",
    [
        {
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_STORAGE_URI": "memory://",
            "RATELIMIT_APPLICATION": "1000 per second",
            "FORGOT_PASSWORD_BASE_URL": "https://superset.example.com",
        }
    ],
    indirect=True,
)


class _SyncThread:
    """Executa o alvo na hora, para o teste observar o envio."""

    def __init__(self, target: Any, **kwargs: Any) -> None:
        self._target = target

    def start(self) -> None:
        self._target()


@pytest.fixture
def fp_env(app: Any, mocker: MockerFixture) -> Iterator[dict[str, Any]]:
    from superset import security_manager

    security_manager.limiter.reset()
    mocker.patch.object(fp_api, "is_feature_enabled", return_value=True)
    # troca so a referencia do modulo da API (o limiter tambem usa threading)
    mocker.patch.object(fp_api, "threading", MagicMock(Thread=_SyncThread))
    send = mocker.patch.object(fp_api, "send_email_smtp")
    find = mocker.patch.object(fp_api.ForgotPasswordRestApi, "_find_user_by_email")
    mocker.patch.object(fp_api.db.session, "commit")
    original = {
        key: app.config.get(key)
        for key in (
            "FORGOT_PASSWORD_IP_RATE_LIMIT",
            "FORGOT_PASSWORD_EMAIL_RATE_LIMIT",
            "RESET_PASSWORD_IP_RATE_LIMIT",
        )
    }
    yield {"send": send, "find": find, "app": app}
    app.config.update(original)
    security_manager.limiter.reset()


def _user(password: str = "old-hash") -> MagicMock:  # noqa: S107
    user = MagicMock()
    user.id = 1
    user.email = "Alguem@Example.com"
    user.first_name = "Alguem"
    user.is_active = True
    user.password = password
    return user


def test_request_reset_rate_limited_by_ip(client: Any, fp_env: dict) -> None:
    fp_env["app"].config["FORGOT_PASSWORD_IP_RATE_LIMIT"] = "3 per minute"  # noqa: S105
    fp_env["find"].return_value = None
    for i in range(3):
        resp = client.post(REQUEST_URL, json={"email": f"u{i}@example.com"})
        assert resp.status_code == 200
    resp = client.post(REQUEST_URL, json={"email": "u9@example.com"})
    assert resp.status_code == 429


def test_request_reset_rate_limited_by_email(client: Any, fp_env: dict) -> None:
    fp_env["app"].config["FORGOT_PASSWORD_IP_RATE_LIMIT"] = "100 per minute"  # noqa: S105
    fp_env["app"].config["FORGOT_PASSWORD_EMAIL_RATE_LIMIT"] = "2 per hour"  # noqa: S105
    fp_env["find"].return_value = None
    assert client.post(REQUEST_URL, json={"email": "a@example.com"}).status_code == 200
    # normalizacao: maiusculas contam como o mesmo email
    assert client.post(REQUEST_URL, json={"email": "A@Example.com"}).status_code == 200
    assert client.post(REQUEST_URL, json={"email": "a@example.com"}).status_code == 429
    # outro email continua liberado
    assert client.post(REQUEST_URL, json={"email": "b@example.com"}).status_code == 200


def test_request_reset_same_response_known_unknown_and_smtp_failure(
    client: Any, fp_env: dict
) -> None:
    fp_env["find"].return_value = None
    unknown = client.post(REQUEST_URL, json={"email": "x@example.com"})

    fp_env["find"].return_value = _user()
    known = client.post(REQUEST_URL, json={"email": "alguem@example.com"})
    assert fp_env["send"].call_count == 1

    fp_env["send"].side_effect = RuntimeError("smtp down")
    smtp_fail = client.post(REQUEST_URL, json={"email": "alguem2@example.com"})

    assert unknown.status_code == known.status_code == smtp_fail.status_code == 200
    assert unknown.json == known.json == smtp_fail.json


def test_reset_rate_limited_by_ip(client: Any, fp_env: dict) -> None:
    fp_env["app"].config["RESET_PASSWORD_IP_RATE_LIMIT"] = "2 per minute"  # noqa: S105
    body = {"token": "invalido", "password": "nova-senha-1", "password_confirm": "x"}
    assert client.post(RESET_URL, json=body).status_code == 400
    assert client.post(RESET_URL, json=body).status_code == 400
    assert client.post(RESET_URL, json=body).status_code == 429
    # o limite do reset nao consome o do request
    fp_env["find"].return_value = None
    assert client.post(REQUEST_URL, json={"email": "c@example.com"}).status_code == 200
