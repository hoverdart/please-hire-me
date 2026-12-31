"""Applicant-specific provider credentials. Never return secrets to the dashboard."""
from __future__ import annotations
import json
import os
import shutil
import signal
import subprocess
from .util import atomic_json, private_dir, Blocked


def key_path(store):return private_dir(store.root/'integrations')/'provider-key.json'


def save_key(store,provider,key):
    if provider not in ('openai-api','anthropic-api'):raise ValueError('Select an API provider first')
    if not isinstance(key,str) or not 20<=len(key)<=512 or any(c.isspace() for c in key):raise ValueError('Invalid API key')
    atomic_json(key_path(store),{'provider':provider,'key':key})


def api_key(store,provider):
    path=key_path(store)
    if path.is_symlink():raise Blocked('provider_unavailable','Unsafe key file')
    try:data=json.loads(path.read_text())
    except (OSError,ValueError):raise Blocked('provider_unavailable','Save an API key for the selected provider') from None
    if not isinstance(data,dict) or data.get('provider')!=provider:raise Blocked('provider_unavailable','Key belongs to a different provider')
    key=data.get('key')
    if not isinstance(key,str) or not 20<=len(key)<=512 or any(c.isspace() for c in key):raise Blocked('provider_unavailable','Save a valid API key')
    return key


# A login check can refresh the subscription token. On a loaded Pi that took
# over 10 seconds; killing it then left the rotated token in an unrenamed temp
# file, and the next refresh signed the CLI out. Give it time, then ask it to
# stop before forcing it.
LOGIN_CHECK_SECONDS=60
LOGIN_STOP_SECONDS=15


def _cli_status(args,env):
    process=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                             text=True,env=env,start_new_session=True)
    try:stdout,stderr=process.communicate(timeout=LOGIN_CHECK_SECONDS)
    except subprocess.TimeoutExpired:
        try:os.killpg(process.pid,signal.SIGTERM)
        except ProcessLookupError:pass
        try:process.communicate(timeout=LOGIN_STOP_SECONDS)
        except subprocess.TimeoutExpired:
            try:os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            process.communicate()
        raise
    return subprocess.CompletedProcess(args,process.returncode,stdout,stderr)


def status(store,verify=False):
    s=store.settings();provider=s['provider'];result={'provider':provider,'model':s['provider_model'],'ready':False}
    if provider.endswith('-api'):
        try:api_key(store,provider);result['ready']=bool(s['provider_model'])
        except Blocked:pass
        result['message']='API key and model selected. Credentials are checked on the first request.' if result['ready'] else 'Save an API key and model ID.'
        return result
    binary=shutil.which('claude' if provider=='claude-cli' else 'codex')
    result['installed']=bool(binary);result['ready']=bool(binary)
    result['message']='Installed; check login before enabling applications.' if binary else 'Install the selected CLI, then sign in in your terminal.'
    if verify and binary:
        from .provider import cli_env
        args=[binary,'auth','status'] if provider=='claude-cli' else [binary,'login','status']
        try:
            r=_cli_status(args,cli_env())
            if provider=='claude-cli':
                data=json.loads(r.stdout);ready=not r.returncode and isinstance(data,dict) and data.get('loggedIn') is True and data.get('authMethod')=='claude.ai' and not data.get('apiKeySource') and data.get('subscriptionType') in ('pro','max','team','enterprise')
            else:ready=not r.returncode and 'chatgpt' in (r.stdout+r.stderr).casefold()
            result['ready']=bool(ready);result['message']='Subscription login verified.' if ready else 'Sign into a subscription account in your terminal; API login is a separate provider choice.'
        except (OSError,ValueError,subprocess.TimeoutExpired):result.update(ready=False,message='Could not verify CLI login.')
    return result
