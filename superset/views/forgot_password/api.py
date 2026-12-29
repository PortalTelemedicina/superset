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

from __future__ import annotations

import hashlib
import logging
import threading
from typing import Any

from flask import current_app as app, request, Response
from flask_appbuilder.api import expose, safe
from flask_appbuilder.utils.limit import Limit
from flask_limiter.util import get_remote_address
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from marshmallow import ValidationError
from sqlalchemy import func
from sqlalchemy.orm.exc import MultipleResultsFound
from werkzeug.security import generate_password_hash

from superset import is_feature_enabled
from superset.extensions import db
from superset.utils.core import send_email_smtp
from superset.views.base_api import BaseSupersetApi, requires_json, statsd_metrics
from superset.views.forgot_password.schemas import (
    ForgotPasswordRequestSchema,
    ResetPasswordRequestSchema,
)
from superset.views.forgot_password.tokens import (
    generate_reset_token,
    load_reset_token,
    token_matches_user,
)

logger = logging.getLogger(__name__)

REQUEST_RESET_ENDPOINT = "ForgotPasswordRestApi.request_reset"
RESET_PASSWORD_ENDPOINT = "ForgotPasswordRestApi.reset_password"  # noqa: S105

# Defaults usados quando a config nao define os limites (ver superset/config.py).
DEFAULT_FORGOT_PASSWORD_IP_RATE_LIMIT = "5 per minute;20 per hour"  # noqa: S105
DEFAULT_FORGOT_PASSWORD_EMAIL_RATE_LIMIT = "3 per hour"  # noqa: S105
DEFAULT_RESET_PASSWORD_IP_RATE_LIMIT = "10 per minute;50 per hour"  # noqa: S105


def _forgot_password_ip_limit() -> str:
    return app.config.get(
        "FORGOT_PASSWORD_IP_RATE_LIMIT", DEFAULT_FORGOT_PASSWORD_IP_RATE_LIMIT
    )


def _forgot_password_email_limit() -> str:
    return app.config.get(
        "FORGOT_PASSWORD_EMAIL_RATE_LIMIT", DEFAULT_FORGOT_PASSWORD_EMAIL_RATE_LIMIT
    )


def _reset_password_ip_limit() -> str:
    return app.config.get(
        "RESET_PASSWORD_IP_RATE_LIMIT", DEFAULT_RESET_PASSWORD_IP_RATE_LIMIT
    )


def _email_rate_limit_key() -> str:
    """Chave do limiter por email (normalizado e com hash, sem PII no storage).

    Cai para o IP quando o corpo nao tem um email valido, para que um corpo
    malformado nao escape do limite.
    """
    payload = request.get_json(silent=True)
    email = payload.get("email") if isinstance(payload, dict) else None
    if isinstance(email, str) and email.strip():
        digest = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()
        return f"forgot-password-email:{digest}"
    return get_remote_address()


class ForgotPasswordRestApi(BaseSupersetApi):
    """REST API for self-service password reset.

    Both endpoints are public (no @protect decorator) since
    unauthenticated users need to access them.
    """

    resource_name = "forgot-password"
    openapi_spec_tag = "Forgot Password"

    # Endpoints publicos: precisam de rate limit proprio. O limite de auth do
    # FAB (AUTH_RATE_LIMIT) so cobre o blueprint do AuthView. Os limites do FAB
    # sao aplicados ao blueprint inteiro, por isso cada um e restrito ao seu
    # endpoint via exempt_when (contadores por rota sao independentes).
    limits = [
        Limit(
            limit_value=_forgot_password_ip_limit,
            key_func=None,  # key_func padrao do limiter (IP / RATELIMIT_KEY_FUNC)
            methods=("POST",),
            exempt_when=lambda: request.endpoint != REQUEST_RESET_ENDPOINT,
        ),
        Limit(
            limit_value=_forgot_password_email_limit,
            key_func=_email_rate_limit_key,
            methods=("POST",),
            exempt_when=lambda: request.endpoint != REQUEST_RESET_ENDPOINT,
        ),
        Limit(
            limit_value=_reset_password_ip_limit,
            key_func=None,
            methods=("POST",),
            exempt_when=lambda: request.endpoint != RESET_PASSWORD_ENDPOINT,
        ),
    ]
    openapi_spec_component_schemas = (
        ForgotPasswordRequestSchema,
        ResetPasswordRequestSchema,
    )

    def _get_serializer(self) -> URLSafeTimedSerializer:
        """Create a timed serializer using app secret and a dedicated salt."""
        return URLSafeTimedSerializer(
            app.config["SECRET_KEY"],
            salt=app.config.get("FORGOT_PASSWORD_TOKEN_SALT", "forgot-password-salt"),
        )

    def _find_user_by_email(self, email: str) -> Any:
        """Busca o usuário pelo email sem diferenciar maiúsculas.

        O find_user do FAB compara o email exato, então quem tinha maiúscula
        no cadastro nunca era encontrado.
        """
        sm = self.appbuilder.sm
        try:
            return (
                sm.session.query(sm.user_model)
                .filter(func.lower(sm.user_model.email) == email.strip().lower())
                .one_or_none()
            )
        except MultipleResultsFound:
            logger.error("Multiple users found for the same email (case-insensitive)")
            return None

    def _get_reset_url(self, token: str) -> str:
        base_url = app.config.get("FORGOT_PASSWORD_BASE_URL")
        if not base_url:
            base_url = request.host_url.rstrip("/")
        return f"{base_url}/reset-password/?token={token}"

    def _send_reset_email(
        self,
        email: str,
        reset_url: str,
        first_name: str,
        smtp_config: dict[str, Any] | None = None,
    ) -> None:
        subject = "Superset – Redefinição de Senha"
        html_content = f"""
        <html>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
            <h2>Olá, {first_name}!</h2>
            <p>Recebemos uma solicitação para redefinir sua senha no Superset.</p>
            <p>Clique no botão abaixo para criar uma nova senha:</p>
            <p>
                <a href="{reset_url}"
                   style="background-color: #0983C6; color: white;
                          padding: 12px 24px; text-decoration: none;
                          border-radius: 4px; display: inline-block;">
                    Redefinir Senha
                </a>
            </p>
            <p style="color: #666; font-size: 12px;">
                Este link expira em 1 hora. Se você não solicitou essa
                redefinição, ignore este email com segurança.
            </p>
        </body>
        </html>
        """
        smtp_config = smtp_config or self._get_smtp_config()
        send_email_smtp(
            to=email,
            subject=subject,
            html_content=html_content,
            config=smtp_config,
        )

    @staticmethod
    def _get_smtp_config() -> dict[str, Any]:
        return {
            "SMTP_HOST": app.config["SMTP_HOST"],
            "SMTP_PORT": app.config["SMTP_PORT"],
            "SMTP_STARTTLS": app.config["SMTP_STARTTLS"],
            "SMTP_SSL": app.config["SMTP_SSL"],
            "SMTP_USER": app.config["SMTP_USER"],
            "SMTP_PASSWORD": app.config["SMTP_PASSWORD"],
            "SMTP_MAIL_FROM": app.config["SMTP_MAIL_FROM"],
            "SMTP_SSL_SERVER_AUTH": app.config["SMTP_SSL_SERVER_AUTH"],
            "EMAIL_HEADER_MUTATOR": app.config["EMAIL_HEADER_MUTATOR"],
        }

    def _dispatch_reset_email(
        self, email: str, reset_url: str, first_name: str, user_id: Any
    ) -> None:
        """Envia o email fora do ciclo da requisicao.

        O envio SMTP sincrono deixava a resposta para emails cadastrados bem
        mais lenta que para os nao cadastrados (oraculo de tempo), e a falha de
        SMTP virava 500 so para emails existentes (oraculo de enumeracao).
        """
        # pylint: disable=protected-access
        flask_app = app._get_current_object()  # type: ignore[attr-defined]
        smtp_config = self._get_smtp_config()

        def _send() -> None:
            with flask_app.app_context():
                try:
                    self._send_reset_email(email, reset_url, first_name, smtp_config)
                    logger.info("Password reset email sent to user id=%s", user_id)
                except Exception:  # pylint: disable=broad-except
                    logger.exception(
                        "Failed to send password reset email to user id=%s", user_id
                    )

        threading.Thread(
            target=_send, name="forgot-password-email", daemon=True
        ).start()

    @expose("/request", methods=("POST",))
    @safe
    @statsd_metrics
    @requires_json
    def request_reset(self) -> Response:
        """Request a password reset email.
        ---
        post:
          summary: Request password reset
          description: >-
            Sends a password reset email if the email exists.
            Always returns 200 to prevent email enumeration.
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/ForgotPasswordRequestSchema'
          responses:
            200:
              description: Request processed
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            400:
              $ref: '#/components/responses/400'
            403:
              description: Feature not enabled
        """
        if not is_feature_enabled("ENABLE_FORGOT_PASSWORD"):
            return self.response_403()

        try:
            data = ForgotPasswordRequestSchema().load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        email = data["email"].strip().lower()

        # Resposta genérica — OWASP: prevenção de enumeração de emails
        generic_response = self.response(
            200,
            message="Se o email estiver cadastrado, você receberá "
            "um link para redefinir sua senha.",
        )

        user = self._find_user_by_email(email)
        if not user or not user.is_active:
            logger.info("Password reset requested for unknown/inactive email")
            return generic_response

        # itsdangerous: token URL-safe com timestamp. O payload inclui um
        # fingerprint do hash de senha atual para o token ser de uso único.
        serializer = self._get_serializer()
        token = generate_reset_token(serializer, app.config["SECRET_KEY"], user)

        try:
            reset_url = self._get_reset_url(token)
            self._dispatch_reset_email(user.email, reset_url, user.first_name, user.id)
        except Exception:  # pylint: disable=broad-except
            # Nunca diferenciar a resposta: falha aqui nao pode revelar o email.
            logger.exception(
                "Failed to dispatch password reset email to user id=%s", user.id
            )

        return generic_response

    @expose("/reset", methods=("POST",))
    @safe
    @statsd_metrics
    @requires_json
    def reset_password(self) -> Response:
        """Reset password using a valid token.
        ---
        post:
          summary: Reset password with token
          description: >-
            Validates the reset token and updates the user password.
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/ResetPasswordRequestSchema'
          responses:
            200:
              description: Password reset successful
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            400:
              $ref: '#/components/responses/400'
            403:
              description: Feature not enabled or invalid token
        """
        if not is_feature_enabled("ENABLE_FORGOT_PASSWORD"):
            return self.response_403()

        try:
            data = ResetPasswordRequestSchema().load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        token = data["token"]
        new_password = data["password"]

        # itsdangerous: valida assinatura + verifica expiração
        serializer = self._get_serializer()
        max_age = app.config.get("FORGOT_PASSWORD_TOKEN_EXPIRATION", 3600)

        try:
            payload = load_reset_token(serializer, token, max_age=max_age)
        except SignatureExpired:
            logger.warning("Expired password reset token used")
            return self.response_400(
                message="O link de redefinição expirou. Solicite um novo."
            )
        except BadSignature:
            logger.warning("Invalid password reset token used")
            return self.response_400(message="Link de redefinição inválido.")

        # FOR UPDATE serializa resets concorrentes com o mesmo token: o segundo
        # só lê a linha depois do commit do primeiro e vê o hash novo.
        sm = self.appbuilder.sm
        user = (
            sm.session.query(sm.user_model)
            .filter(sm.user_model.id == payload["uid"])
            .with_for_update()
            .one_or_none()
        )
        if not token_matches_user(payload, app.config["SECRET_KEY"], user):
            # Token já usado (senha mudou depois da emissão) ou de outro usuário
            logger.warning("Reused or stale password reset token used")
            return self.response_400(message="Link de redefinição inválido.")
        if not user.is_active:
            return self.response_400(message="Usuário não encontrado ou inativo.")

        # Mesmo padrão de hash usado em views/users/api.py
        user.password = generate_password_hash(
            password=new_password,
            method=app.config.get("FAB_PASSWORD_HASH_METHOD", "scrypt"),
            salt_length=app.config.get("FAB_PASSWORD_HASH_SALT_LENGTH", 16),
        )
        db.session.commit()

        logger.info("Password reset successful for user id=%s", user.id)
        return self.response(200, message="Senha redefinida com sucesso!")
