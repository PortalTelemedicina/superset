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
"""Token de redefinição de senha de uso único.

O token assinado carrega o id do usuário, o email e um fingerprint do hash de
senha atual. Quando a senha muda (inclusive pelo próprio reset), o fingerprint
deixa de bater e o token morre, sem precisar de tabela de tokens usados.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from itsdangerous import BadSignature, URLSafeTimedSerializer


def password_fingerprint(secret_key: str | bytes, password_hash: str | None) -> str:
    """HMAC do hash de senha atual.

    Usa HMAC com a SECRET_KEY porque o payload do itsdangerous é só assinado,
    não cifrado; assim nada derivado do hash fica legível na URL.
    """
    key = secret_key.encode() if isinstance(secret_key, str) else secret_key
    return hmac.new(key, (password_hash or "").encode(), hashlib.sha256).hexdigest()[
        :32
    ]


def generate_reset_token(
    serializer: URLSafeTimedSerializer,
    secret_key: str | bytes,
    user: Any,
) -> str:
    return serializer.dumps(
        {
            "uid": user.id,
            "email": user.email,
            "pwd": password_fingerprint(secret_key, user.password),
        }
    )


def load_reset_token(
    serializer: URLSafeTimedSerializer, token: str, max_age: int
) -> dict[str, Any]:
    """Valida assinatura e validade. Tokens no formato antigo são recusados."""
    payload = serializer.loads(token, max_age=max_age)
    if not isinstance(payload, dict) or not {"uid", "email", "pwd"} <= set(payload):
        raise BadSignature("Formato de token de redefinição inválido")
    return payload


def token_matches_user(
    payload: dict[str, Any], secret_key: str | bytes, user: Any
) -> bool:
    """True só se o token foi emitido para este usuário e a senha não mudou."""
    if user is None or payload.get("uid") != user.id:
        return False
    if str(payload.get("email", "")).lower() != (user.email or "").lower():
        return False
    return hmac.compare_digest(
        str(payload.get("pwd", "")),
        password_fingerprint(secret_key, user.password),
    )
