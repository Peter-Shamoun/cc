"""Entra ID + Cognito over HTTP: the Hosted UI authorization-code flow with PKCE, the group -> customer mapping,
and the lifecycle and failure cases a client written against real Cognito has to handle."""
import base64
import hashlib
import html
import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request

import pytest

from claimclarity_sim.aws import LocalAWS
from claimclarity_sim.aws.errors import AccessDenied, AuthError, InvalidIdentityToken
from claimclarity_sim.aws.identity import EntraID, customer_group_name, verify_jwt
from claimclarity_sim.aws.identity_http import local_url
from claimclarity_sim.infra import provision
from claimclarity_sim.query import login
from claimclarity_sim.world import add_user

APP_CALLBACK = "https://app.example/api/auth/callback"
ANA, ADA, MULTI, NOBODY = "analyst@labcorp.example", "ada@xifin.example", "multi@xifin.example", "nobody@xifin.example"


class _DoNotFollowRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_BROWSER = urllib.request.build_opener(_DoNotFollowRedirects)


def http(url: str, form: dict | None = None) -> tuple[int, dict, bytes]:
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    try:
        with _BROWSER.open(urllib.request.Request(url, data=data)) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as answered:
        return answered.code, dict(answered.headers), answered.read()


def query_of(url: str) -> dict:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


@pytest.fixture
def idp(tmp_path):
    aws = LocalAWS(tmp_path / "aws")
    dep = provision(aws, ["labcorp", "radpartners"], lambda task_env: None)
    add_user(aws, ANA, "labcorp")
    add_user(aws, ADA, "labcorp", groups=("claimclarity-users", "claimclarity-customer-admins"))
    add_user(aws, MULTI, "labcorp")
    aws.entra.users[MULTI].groups.append(customer_group_name("radpartners"))
    add_user(aws, NOBODY, None)
    aws.cognito.register_app_client_urls(callback_urls=[APP_CALLBACK], logout_urls=["https://app.example/"])
    endpoint = aws.serve().url
    yield aws, dep, endpoint
    aws.shutdown()


def discovery(aws, endpoint) -> dict:
    status, _, body = http(local_url(f"{aws.cognito.issuer.url}/.well-known/openid-configuration", endpoint))
    assert status == 200
    return json.loads(body)


def start(aws, endpoint, **overrides) -> tuple[int, dict, dict]:
    """GET the Hosted UI authorize URL as the app builds it: (status, headers, the PKCE/state/nonce it used)."""
    verifier = secrets.token_urlsafe(64)
    used = {"state": secrets.token_urlsafe(16), "nonce": secrets.token_urlsafe(16), "code_verifier": verifier}
    params = {"response_type": "code", "client_id": aws.cognito.client_id, "redirect_uri": APP_CALLBACK,
              "scope": "openid email", "state": used["state"], "nonce": used["nonce"],
              "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode(),
              "code_challenge_method": "S256", **overrides}
    url = discovery(aws, endpoint)["authorization_endpoint"] + "?" + urllib.parse.urlencode(
        {k: v for k, v in params.items() if v is not None})
    status, headers, _ = http(local_url(url, endpoint))
    return status, headers, used


def browser_sign_in(aws, endpoint, upn: str, **overrides) -> tuple[dict, dict]:
    """The whole browser leg, up to the app's callback: (the callback's query, what the app used)."""
    status, headers, used = start(aws, endpoint, **overrides)
    assert status == 302 and "/login.microsoftonline.com/" in headers["Location"]
    status, _, picker = http(headers["Location"])
    assert status == 200 and upn.encode() in picker
    link = next(html.unescape(href) for href in re.findall(r"href='([^']+)'", picker.decode())
                if f"mock_signed_in_upn={urllib.parse.quote(upn)}" in html.unescape(href))
    status, headers, _ = http(endpoint + link)                     # Entra -> Cognito /oauth2/idpresponse
    assert status == 302 and "/oauth2/idpresponse" in headers["Location"]
    status, headers, _ = http(headers["Location"])                 # Cognito -> the app's redirect_uri
    assert status == 302 and headers["Location"].startswith(APP_CALLBACK)
    callback = query_of(headers["Location"])
    assert callback["state"] == used["state"]
    return callback, used


def redeem(aws, endpoint, code: str, code_verifier: str, redirect_uri: str = APP_CALLBACK) -> tuple[int, dict]:
    status, _, body = http(local_url(discovery(aws, endpoint)["token_endpoint"], endpoint), {
        "grant_type": "authorization_code", "client_id": aws.cognito.client_id, "code": code,
        "redirect_uri": redirect_uri, "code_verifier": code_verifier})
    return status, json.loads(body)


def refresh(aws, endpoint, refresh_token: str) -> tuple[int, dict]:
    status, _, body = http(local_url(discovery(aws, endpoint)["token_endpoint"], endpoint), {
        "grant_type": "refresh_token", "client_id": aws.cognito.client_id, "refresh_token": refresh_token})
    return status, json.loads(body)


def claims_via_jwks(aws, endpoint, token: str) -> dict:
    _, _, jwks = http(local_url(discovery(aws, endpoint)["jwks_uri"], endpoint))
    return verify_jwt(token, json.loads(jwks), aws.cognito.issuer.url, None, aws.clock())


def signed_in_tokens(aws, endpoint, upn: str = ANA) -> dict:
    callback, used = browser_sign_in(aws, endpoint, upn)
    status, tokens = redeem(aws, endpoint, callback["code"], used["code_verifier"])
    assert status == 200, tokens
    return tokens


# --- the happy path -----------------------------------------------------------------------------
def test_code_flow_with_pkce_issues_id_access_and_refresh_tokens(idp):
    aws, dep, endpoint = idp
    callback, used = browser_sign_in(aws, endpoint, ANA)
    status, tokens = redeem(aws, endpoint, callback["code"], used["code_verifier"])
    assert status == 200 and tokens["token_type"] == "Bearer" and tokens["expires_in"] == aws.cognito.id_ttl
    id_claims = claims_via_jwks(aws, endpoint, tokens["id_token"])
    assert id_claims["token_use"] == "id" and id_claims["aud"] == aws.cognito.client_id
    assert id_claims["custom:customer"] == "labcorp" and id_claims["nonce"] == used["nonce"]
    assert id_claims["https://aws.amazon.com/tags"]["principal_tags"]["customer"] == ["labcorp"]
    access_claims = claims_via_jwks(aws, endpoint, tokens["access_token"])
    assert access_claims["token_use"] == "access" and access_claims["scope"] == "openid email"
    assert "aud" not in access_claims and "custom:customer" not in access_claims
    # STS takes the id token for this customer's role only, and never the access token (no aud, no tags)
    assert aws.sts.assume_role_with_web_identity(dep.reader_role("labcorp"), "ok", tokens["id_token"], 900)
    with pytest.raises(AccessDenied):
        aws.sts.assume_role_with_web_identity(dep.reader_role("radpartners"), "steal", tokens["id_token"], 900)
    with pytest.raises(InvalidIdentityToken):
        aws.sts.assume_role_with_web_identity(dep.reader_role("labcorp"), "acc", tokens["access_token"], 900)
    with pytest.raises(InvalidIdentityToken):
        aws.cognito.verify_id_token(tokens["access_token"])


def test_discovery_documents_and_jwks_have_the_real_shape(idp):
    aws, _, endpoint = idp
    cognito = discovery(aws, endpoint)
    assert cognito["issuer"] == f"https://cognito-idp.us-west-2.amazonaws.com/{aws.cognito.pool_id}"
    assert cognito["token_endpoint"] == f"https://{aws.cognito.domain_host}/oauth2/token"
    assert cognito["code_challenge_methods_supported"] == ["S256"]
    status, _, body = http(local_url(f"https://login.microsoftonline.com/{aws.entra.tenant_id}/v2.0/"
                                     ".well-known/openid-configuration", endpoint))
    entra = json.loads(body)
    assert status == 200 and entra["issuer"] == aws.entra.issuer.url
    _, _, keys = http(local_url(entra["jwks_uri"], endpoint))
    assert {"kid", "kty", "alg", "use", "n", "e"} <= set(json.loads(keys)["keys"][0])


# --- authorization code, PKCE, redirect_uri, state ------------------------------------------------
def test_authorization_code_is_single_use_short_lived_and_bound_to_verifier_and_redirect_uri(idp):
    aws, _, endpoint = idp
    callback, used = browser_sign_in(aws, endpoint, ANA)
    assert redeem(aws, endpoint, callback["code"], "wrong-verifier-" + "x" * 40) == (400, {"error": "invalid_grant"})
    assert redeem(aws, endpoint, callback["code"], used["code_verifier"]) == (400, {"error": "invalid_grant"})  # burnt

    callback, used = browser_sign_in(aws, endpoint, ANA)
    assert redeem(aws, endpoint, callback["code"], used["code_verifier"], "https://evil.example/cb")[1] == \
        {"error": "invalid_grant"}

    callback, used = browser_sign_in(aws, endpoint, ANA)
    aws.clock.advance(301)                                         # Cognito codes live 5 minutes
    assert redeem(aws, endpoint, callback["code"], used["code_verifier"])[1] == {"error": "invalid_grant"}

    callback, used = browser_sign_in(aws, endpoint, ANA)
    assert redeem(aws, endpoint, callback["code"], used["code_verifier"])[0] == 200
    assert redeem(aws, endpoint, callback["code"], used["code_verifier"]) == (400, {"error": "invalid_grant"})


def test_token_endpoint_request_errors(idp):
    aws, _, endpoint = idp
    token_url = local_url(discovery(aws, endpoint)["token_endpoint"], endpoint)
    assert http(token_url, {"client_id": aws.cognito.client_id})[0] == 400
    status, _, body = http(token_url, {"grant_type": "password", "client_id": aws.cognito.client_id})
    assert (status, json.loads(body)) == (400, {"error": "unsupported_grant_type"})
    status, _, body = http(token_url, {"grant_type": "authorization_code", "client_id": "nope", "code": "c"})
    assert (status, json.loads(body)) == (401, {"error": "invalid_client"})
    status, _, body = http(token_url, {"grant_type": "authorization_code", "client_id": aws.cognito.client_id})
    assert json.loads(body) == {"error": "invalid_request"}


def test_unregistered_redirect_uri_gets_an_error_page_never_a_redirect(idp):
    aws, _, endpoint = idp
    status, headers, _ = start(aws, endpoint, redirect_uri="https://evil.example/cb")
    assert status == 400 and "Location" not in headers
    status, headers, _ = start(aws, endpoint, client_id="not-a-client")
    assert status == 400 and "Location" not in headers
    # after redirect_uri is validated, errors go back to it with the app's state
    status, headers, used = start(aws, endpoint, code_challenge=None)
    assert status == 302 and query_of(headers["Location"])["error"] == "invalid_request"
    assert query_of(headers["Location"])["state"] == used["state"]
    status, headers, _ = start(aws, endpoint, scope="openid aws.cognito.signin.user.admin")
    assert query_of(headers["Location"])["error"] == "invalid_scope"
    status, headers, _ = start(aws, endpoint, code_challenge_method="plain")
    assert query_of(headers["Location"])["error"] == "invalid_request"


def test_idpresponse_state_is_single_use_and_entra_nonce_is_checked(idp):
    aws, _, endpoint = idp
    status, headers, _ = start(aws, endpoint)
    federation_state = query_of(headers["Location"])["state"]
    entra_redirect = aws.entra.authorize(aws.entra.tenant_id, query_of(headers["Location"]), ANA)
    assert http(local_url(entra_redirect, endpoint))[0] == 302
    assert http(local_url(entra_redirect, endpoint))[0] == 400            # same state again: unknown
    forged = local_url(f"{aws.cognito.idp_response_url}?code=x&state=not-ours", endpoint)
    assert http(forged)[0] == 400
    assert federation_state not in aws.cognito.pending_federations
    with pytest.raises(AuthError) as refused:                               # Entra token minted for another request
        aws.cognito._verified_entra_claims(aws.entra.sign_in(ANA, nonce="other"), "expected")
    assert refused.value.code == "InvalidNonce"


def test_logout_redirects_only_to_registered_sign_out_urls(idp):
    aws, _, endpoint = idp
    logout = local_url(discovery(aws, endpoint)["end_session_endpoint"], endpoint)
    status, headers, _ = http(logout + "?" + urllib.parse.urlencode(
        {"client_id": aws.cognito.client_id, "logout_uri": "https://app.example/"}))
    assert status == 302 and headers["Location"] == "https://app.example/"
    status, headers, _ = http(logout + "?" + urllib.parse.urlencode(
        {"client_id": aws.cognito.client_id, "logout_uri": "https://evil.example/"}))
    assert status == 400 and "Location" not in headers


# --- Entra refusals --------------------------------------------------------------------------------
@pytest.mark.parametrize("aadsts_code, oauth_error", [("AADSTS50076", "interaction_required"),
                                                       ("AADSTS50079", "interaction_required"),
                                                       ("AADSTS53003", "access_denied")])
def test_mfa_and_conditional_access_failures_reach_the_app_as_oauth_errors(idp, aadsts_code, oauth_error):
    aws, _, endpoint = idp
    aws.entra.set_conditional_access_failure(ANA, aadsts_code)
    callback, _ = browser_sign_in(aws, endpoint, ANA)
    assert callback["error"] == oauth_error and callback["error_description"].startswith(aadsts_code)
    assert "code" not in callback
    with pytest.raises(AuthError) as refused:
        login(aws, ANA)
    assert refused.value.code == aadsts_code
    aws.entra.set_conditional_access_failure(ANA, None)
    assert login(aws, ANA)


def test_disabled_and_unassigned_entra_users_are_refused(idp):
    aws, _, endpoint = idp
    aws.entra.users[ANA].enabled = False
    callback, _ = browser_sign_in(aws, endpoint, ANA)
    assert callback["error"] == "access_denied" and "AADSTS50057" in callback["error_description"]
    aws.entra.add_user("guest@xifin.example", ["some-other-app"])
    callback, _ = browser_sign_in(aws, endpoint, "guest@xifin.example")
    assert "AADSTS50105" in callback["error_description"]


def test_tenant_mismatch_is_refused(idp, tmp_path):
    aws, _, endpoint = idp
    other_tenant = EntraID("contoso.example", aws.entra.client_id, ["claimclarity-users"], aws.clock)
    other_tenant.add_user(ANA, ["claimclarity-users", customer_group_name("labcorp")])
    with pytest.raises(InvalidIdentityToken):                     # other issuer, other keys
        aws.cognito.federated_sign_in(other_tenant.sign_in(ANA))
    status, _, body = http(local_url("https://login.microsoftonline.com/contoso.example/oauth2/v2.0/authorize?"
                                     + urllib.parse.urlencode({"client_id": aws.entra.client_id}), endpoint))
    assert status == 400 and b"AADSTS90002" in body
    status, _, body = http(local_url("https://login.microsoftonline.com/contoso.example/oauth2/v2.0/token", endpoint),
                           {"grant_type": "authorization_code"})
    assert status == 400 and json.loads(body)["error_codes"] == [90002]


def test_entra_token_endpoint_requires_the_client_secret_and_single_use_codes(idp):
    aws, _, endpoint = idp
    token_url = local_url(aws.entra.discovery_document()["token_endpoint"], endpoint)
    status, headers, _ = start(aws, endpoint)
    entra_callback = query_of(aws.entra.authorize(aws.entra.tenant_id, query_of(headers["Location"]), ANA))
    form = {"grant_type": "authorization_code", "client_id": aws.entra.client_id, "code": entra_callback["code"],
            "redirect_uri": aws.cognito.idp_response_url, "client_secret": "wrong"}
    status, _, body = http(token_url, form)
    assert status == 401 and json.loads(body)["error_codes"] == [7000215]
    status, _, body = http(token_url, {**form, "client_secret": aws.entra.client_secret})
    assert status == 200 and json.loads(body)["id_token"]
    status, _, body = http(token_url, {**form, "client_secret": aws.entra.client_secret})
    assert json.loads(body)["error"] == "invalid_grant" and json.loads(body)["error_codes"] == [54005]


# --- group -> customer mapping ----------------------------------------------------------------------
def test_no_mapped_group_and_several_customers_fail_closed(idp):
    aws, _, endpoint = idp
    callback, _ = browser_sign_in(aws, endpoint, NOBODY)
    assert callback["error"] == "invalid_request" and "PreTokenGeneration failed" in callback["error_description"]
    callback, _ = browser_sign_in(aws, endpoint, MULTI)
    assert callback["error"] == "invalid_request" and "2 customers" in callback["error_description"]
    with pytest.raises(AuthError) as refused:
        login(aws, MULTI)
    assert refused.value.code == "UserMappedToMultipleCustomers"
    aws.cognito.map_customer_group("ClaimClarity · labcorp (legacy name)", "labcorp")   # two groups, one customer
    aws.entra.users[ANA].groups.append("ClaimClarity · labcorp (legacy name)")
    assert aws.cognito.verify_id_token(login(aws, ANA))["custom:customer"] == "labcorp"


def test_group_changes_take_effect_on_refresh_and_next_sign_in(idp):
    aws, _, endpoint = idp
    tokens = signed_in_tokens(aws, endpoint, ADA)
    claims = claims_via_jwks(aws, endpoint, tokens["id_token"])
    assert claims["custom:transcript_admin"] == "true"
    assert claims["https://aws.amazon.com/tags"]["principal_tags"]["transcript_admin"] == ["true"]

    groups = aws.entra.users[ADA].groups
    groups.remove("claimclarity-customer-admins")                                     # no longer an admin
    status, refreshed = refresh(aws, endpoint, tokens["refresh_token"])
    assert status == 200 and "refresh_token" not in refreshed               # Cognito keeps the caller's
    claims = claims_via_jwks(aws, endpoint, refreshed["id_token"])
    assert "custom:transcript_admin" not in claims and claims["auth_time"] <= claims["iat"]

    groups.remove(customer_group_name("labcorp"))                         # moved to another customer
    groups.append(customer_group_name("radpartners"))
    status, refreshed = refresh(aws, endpoint, tokens["refresh_token"])
    assert claims_via_jwks(aws, endpoint, refreshed["id_token"])["custom:customer"] == "radpartners"

    groups.remove(customer_group_name("radpartners"))                  # removed from ClaimClarity
    assert refresh(aws, endpoint, tokens["refresh_token"]) == (400, {"error": "invalid_grant"})
    callback, _ = browser_sign_in(aws, endpoint, ADA)
    assert callback["error"] == "invalid_request"


# --- refresh tokens and disabled users ----------------------------------------------------------------
def test_revoked_and_expired_refresh_tokens_are_refused(idp):
    aws, _, endpoint = idp
    revoke_url = local_url(discovery(aws, endpoint)["revocation_endpoint"], endpoint)
    tokens = signed_in_tokens(aws, endpoint)
    assert refresh(aws, endpoint, tokens["refresh_token"])[0] == 200
    assert http(revoke_url, {"token": tokens["refresh_token"], "client_id": "nope"})[0] == 401
    assert http(revoke_url, {"token": tokens["refresh_token"], "client_id": aws.cognito.client_id})[0] == 200
    assert refresh(aws, endpoint, tokens["refresh_token"]) == (400, {"error": "invalid_grant"})
    assert http(revoke_url, {"token": "unknown", "client_id": aws.cognito.client_id})[0] == 200   # RFC 7009

    tokens = signed_in_tokens(aws, endpoint)
    aws.cognito.admin_user_global_sign_out(aws.cognito.username_for_email(ANA))
    assert refresh(aws, endpoint, tokens["refresh_token"])[1] == {"error": "invalid_grant"}

    tokens = signed_in_tokens(aws, endpoint)
    aws.clock.advance(aws.cognito.refresh_ttl)
    assert refresh(aws, endpoint, tokens["refresh_token"])[1] == {"error": "invalid_grant"}


def test_disabled_users_cannot_sign_in_or_refresh(idp):
    aws, _, endpoint = idp
    tokens = signed_in_tokens(aws, endpoint)
    username = aws.cognito.username_for_email(ANA)
    aws.cognito.admin_disable_user(username)                                # Cognito side
    assert refresh(aws, endpoint, tokens["refresh_token"]) == (400, {"error": "invalid_grant"})
    callback, _ = browser_sign_in(aws, endpoint, ANA)
    assert callback["error"] == "invalid_request" and callback["error_description"] == "User is disabled."
    assert aws.cognito.verify_id_token(tokens["id_token"])                  # issued tokens live until exp

    aws.cognito.users[username].enabled = True
    tokens = signed_in_tokens(aws, endpoint)
    aws.entra.users[ANA].enabled = False                                    # Entra side: seen at refresh
    assert refresh(aws, endpoint, tokens["refresh_token"]) == (400, {"error": "invalid_grant"})


# --- signing keys ----------------------------------------------------------------------------------
def test_signing_key_rotation_keeps_the_old_kid_until_it_is_retired(idp):
    aws, dep, endpoint = idp
    before = login(aws, ANA)
    old_kid = aws.cognito.issuer.active_signing_kid
    new_kid = aws.cognito.issuer.rotate_signing_key()
    after = login(aws, ANA)
    assert json.loads(base64.urlsafe_b64decode(after.split(".")[0] + "=="))["kid"] == new_kid
    _, _, jwks = http(local_url(discovery(aws, endpoint)["jwks_uri"], endpoint))
    assert {key["kid"] for key in json.loads(jwks)["keys"]} == {old_kid, new_kid}
    for token in (before, after):                                           # overlap: both verify, STS too
        assert aws.sts.assume_role_with_web_identity(dep.reader_role("labcorp"), "rot", token, 900)
    aws.cognito.issuer.retire_signing_key(old_kid)
    with pytest.raises(InvalidIdentityToken, match="unknown kid"):
        aws.sts.assume_role_with_web_identity(dep.reader_role("labcorp"), "rot", before, 900)
    assert aws.sts.assume_role_with_web_identity(dep.reader_role("labcorp"), "rot", after, 900)
    with pytest.raises(ValueError):
        aws.cognito.issuer.retire_signing_key(new_kid)                      # the signing key cannot go
