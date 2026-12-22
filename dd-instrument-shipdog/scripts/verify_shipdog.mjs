#!/usr/bin/env node
// Verifies a Shipdog setup without the agent's MCP tools; usage and exit codes are in ../SKILL.md step 4.
import { randomUUID } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { basename } from 'node:path';
import { pathToFileURL } from 'node:url';

export const EXIT = { verified: 0, usage: 1, not_reporting: 2, org_mismatch: 3, blocked: 4, no_snapshot: 5, error: 6, oauth_required: 7, untagged: 8 };
const ENV_FILES = ['.env.local', '.env.development.local', '.env.development', '.env'];
const SNAPSHOT_WAIT_S = 180;
const APP_LOG_WAIT_S = 60;
const SPAN_WAIT_S = 180;
// Finish inside the 10-minute timeout SKILL.md tells agents to give this command.
const RUN_BUDGET_S = 540;
const DISCOVER_TRIES = 4;
const HTTP_TIMEOUT_MS = 60_000;
// Logpoint creation has a 60s server deadline, so MCP calls need more than that.
const MCP_TIMEOUT_MS = 90_000;
export const clock = { sleep: (ms) => new Promise((r) => setTimeout(r, ms)), now: () => Date.now() };

export class VerifyError extends Error {
  constructor(code, reason, status) {
    super(reason);
    this.code = code;
    this.status = status;
  }
}

function validateSpanSince(since) {
  const time = Date.parse(since);
  const date = since.slice(0, 10);
  // Date.parse can roll invalid calendar dates into the next month.
  if (!/^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(since) ||
      !Number.isFinite(time) || new Date(`${date}T00:00:00Z`).toISOString().slice(0, 10) !== date) {
    throw new VerifyError(EXIT.usage, '--since needs an ISO-8601 timestamp with a time zone (e.g. 2026-01-01T12:00:00Z)');
  }
  if (time > clock.now()) throw new VerifyError(EXIT.usage, '--since must not be in the future');
}

export function parseArgs(argv) {
  const out = { command: 'verify', orgWait: 90 };
  const args = [...argv];
  if (args[0] && !args[0].startsWith('--')) out.command = args.shift();
  while (args.length) {
    const flag = args.shift();
    const key = flag.replace(/^--/, '').replace(/-([a-z])/g, (_, c) => c.toUpperCase());
    if (!flag.startsWith('--') || !args.length) throw new VerifyError(EXIT.usage, `bad argument: ${flag}`);
    const value = args.shift();
    if (key === 'line' || key === 'orgWait') {
      out[key] = Number(value);
      if (!Number.isInteger(out[key]) || out[key] <= 0) throw new VerifyError(EXIT.usage, `${flag} needs a positive whole number`);
    } else {
      out[key] = value;
    }
  }
  if (!['verify', 'marker', 'traces'].includes(out.command)) throw new VerifyError(EXIT.usage, `unknown command: ${out.command}`);
  if (out.command === 'traces') {
    if (!out.service || !out.env) throw new VerifyError(EXIT.usage, '--service and --env are required');
    if (out.since !== undefined) validateSpanSince(out.since);
  }
  if (out.command === 'verify') {
    if (!out.service || !out.file) throw new VerifyError(EXIT.usage, '--service and --file are required');
    if (!out.line === !out.method) throw new VerifyError(EXIT.usage, 'pass exactly one of --line or --method');
  }
  return out;
}

export function readEnvFile(text) {
  const vars = {};
  for (const raw of text.split(/\r?\n/)) {
    const m = raw.match(/^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$/);
    if (!m) continue;
    const value = m[2].trim();
    const quoted = value.match(/^(['"])(.*)\1/);
    vars[m[1]] = quoted ? quoted[2] : value.replace(/\s+#.*$/, '');
  }
  return vars;
}

export function loadCredentials(opts, env = process.env, cwd = process.cwd()) {
  const file = opts.envFile || ENV_FILES.map((f) => `${cwd}/${f}`).find((f) => existsSync(f));
  const fromFile = file && existsSync(file) ? readEnvFile(readFileSync(file, 'utf8')) : {};
  const site = opts.site || env.DD_SITE || fromFile.DD_SITE;
  // The launch commands keep an exported key over the env file's, so the service reports with that one.
  const serviceKey = env.DD_API_KEY || fromFile.DD_API_KEY;
  if (!site) throw new VerifyError(EXIT.usage, 'DD_SITE is not set');
  if (!serviceKey) throw new VerifyError(EXIT.usage, "no DD_API_KEY in the project's env file or the environment");
  const auth = env.DD_ACCESS_TOKEN
    ? { Authorization: `Bearer ${env.DD_ACCESS_TOKEN}` }
    : env.DD_APP_KEY ? { 'DD-API-KEY': serviceKey, 'DD-APPLICATION-KEY': env.DD_APP_KEY } : null;
  return { site, serviceKey, auth, tags: env.DD_TAGS, keySource: env.DD_API_KEY ? 'environment' : basename(file) };
}

// The MCP server answers either plain JSON or a server-sent event stream.
export function parseMcpBody(text) {
  const t = text.trim();
  if (t.startsWith('{')) return JSON.parse(t);
  const data = t.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trim()).filter(Boolean);
  if (!data.length) throw new VerifyError(EXIT.error, `unreadable MCP response: ${t.slice(0, 200)}`);
  return JSON.parse(data[data.length - 1]);
}

const isRefusal = (code) => code === EXIT.blocked || code === EXIT.oauth_required;

export function toolPayload(message) {
  if (message.error) {
    const text = message.error.message || JSON.stringify(message.error);
    const failure = classifyToolError(text);
    if (isRefusal(failure.code)) throw failure;
    throw new VerifyError(EXIT.error, `MCP error: ${text}`);
  }
  const r = message.result || {};
  const text = (r.content || []).map((c) => c.text || '').join('\n');
  return { data: r.structuredContent ?? safeJson(text), text, isError: Boolean(r.isError) };
}

function safeJson(text) {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

const BLOCKERS = [
  [/mcp write is not enabled|mcp_write/i, 'MCP write is off for this org: an org admin turns it on under Organization Settings, MCP Server.'],
  [/remote configuration/i, 'Remote Configuration is off: an org admin enables it under Organization Settings, Remote Configuration.'],
  [/live_debugger_write|forbidden|403/i, 'The verifying user lacks a Live Debugger or MCP write permission.'],
  [/strict redaction/i, 'Strict redaction blocks logpoints in this environment: switch it to Targeted on the Live Debugger settings page.'],
];

export function classifyToolError(text) {
  if (/doesn't support Datadog API key and application key logins/i.test(text)) {
    return new VerifyError(EXIT.oauth_required, 'Live Debugger refuses application key logins for this org: verify with the Datadog MCP tools (OAuth sign-in) or DD_ACCESS_TOKEN.');
  }
  // A named permission such as mcp_write must not be mistaken for a disabled org setting.
  if (/\b(?:missing permissions?|lacks (?:mcp_?(?:read|write)|required) permissions?)\b/i.test(text)) {
    return new VerifyError(EXIT.blocked, text.slice(0, 400));
  }
  for (const [re, reason] of BLOCKERS) if (re.test(text)) return new VerifyError(EXIT.blocked, reason);
  if (/not reporting|not found|no instances|unknown service/i.test(text)) {
    return new VerifyError(EXIT.not_reporting, `Live Debugger doesn't see the service yet: ${text.slice(0, 300)}`);
  }
  return new VerifyError(EXIT.error, text.slice(0, 400));
}

export function pickEnvironment(discover, wanted) {
  const all = (discover?.environments || []).filter((e) => !wanted || e.environment === wanted);
  const ready = all.filter((e) => e.can_create_logpoints && (e.instances ?? 1) > 0);
  if (!ready.length && all.some((e) => e.can_create_logpoints === false && (e.instances ?? 1) > 0)) {
    const mode = all.find((e) => e.redaction_mode)?.redaction_mode;
    throw new VerifyError(EXIT.blocked, `Live Debugger can't place logpoints in env ${wanted || all[0].environment}${mode ? ` (redaction ${mode})` : ''}: check the redaction mode and the verifying user's Live Debugger permissions.`);
  }
  if (wanted) return ready[0] || null;
  return new Set(ready.map((e) => e.environment)).size === 1 ? ready[0] : null;
}

const retryable = (e) => e instanceof VerifyError && (e.status === 429 || e.status >= 500);

async function poll(seconds, query, creds, deadline = Infinity) {
  for (let i = 0; i < Math.ceil(seconds / 5); i++) {
    const delayMs = i ? 5_000 : 3_000;
    if (delayMs >= deadline - clock.now()) break;
    await clock.sleep(delayMs);
    const remainingMs = deadline - clock.now();
    if (remainingMs <= 0) break;
    try {
      const hits = await searchLogs(creds, query, Math.min(HTTP_TIMEOUT_MS, remainingMs));
      if (hits.length) return hits[0];
    } catch (e) {
      if (!retryable(e)) throw e;
    }
  }
  return null;
}

async function http(url, init, what, timeoutMs = HTTP_TIMEOUT_MS) {
  let res;
  try {
    res = await fetch(url, { ...init, signal: AbortSignal.timeout(timeoutMs) });
  } catch (e) {
    throw new VerifyError(EXIT.error, `${what}: ${e.cause?.code || e.message}`);
  }
  const body = await res.text();
  if (res.status === 401) {
    throw new VerifyError(EXIT.usage, `${what}: HTTP 401, the keys were rejected by ${new URL(url).host}. Check they are valid for this site.`, 401);
  }
  if (res.status === 403 && new URL(url).host.startsWith('mcp.')) {
    const blocked = classifyToolError(body);
    throw new VerifyError(EXIT.blocked, blocked.code === EXIT.blocked ? blocked.message : `${what}: HTTP 403 from the MCP server. ${BLOCKERS[2][1]}`, 403);
  }
  if (res.status === 403) {
    throw new VerifyError(EXIT.usage, `${what}: HTTP 403 from ${new URL(url).host}. The keys lack a permission this needs, or come from different orgs.`, 403);
  }
  if (!res.ok) throw new VerifyError(EXIT.error, `${what}: HTTP ${res.status} ${body.slice(0, 200)}`, res.status);
  return { body, headers: res.headers };
}

async function searchLogs(creds, query, timeoutMs) {
  const { body } = await http(`https://api.${creds.site}/api/v2/logs/events/search`, {
    method: 'POST',
    headers: { ...creds.auth, 'Content-Type': 'application/json' },
    body: JSON.stringify({ filter: { query, from: 'now-15m', to: 'now' }, page: { limit: 3 } }),
  }, 'searching logs', timeoutMs);
  return JSON.parse(body).data || [];
}

async function searchSpans(creds, query, from, timeoutMs) {
  const { body } = await http(`https://api.${creds.site}/api/v2/spans/events/search`, {
    method: 'POST',
    headers: { ...creds.auth, 'Content-Type': 'application/json' },
    body: JSON.stringify({ data: { type: 'search_request', attributes: { filter: { query, from: from ?? 'now-15m', to: 'now' }, page: { limit: 1 } } } }),
  }, 'searching spans', timeoutMs);
  return JSON.parse(body).data || [];
}

// Snapshots can carry git tags that spans lack, so spans are checked on their own.
// No `@_top_level:1`: agentless spans don't carry it.
// Spans become searchable a while after they're sent, so keep looking before calling them missing.
async function spanGit(creds, service, env, commit, deadline, since) {
  const base = `service:"${service}" env:"${env}"`, sha = commit || '*';
  const native = `(git.commit.sha:${sha} OR @git.commit.sha:${sha}) (git.repository_url:* OR @git.repository_url:*)`;
  const otel = `@vcs.ref.head.revision:${sha} @vcs.repository.url.full:*`;
  const requestBudget = () => Math.min(HTTP_TIMEOUT_MS, deadline - clock.now());
  let last = 'unknown';
  for (let i = 0; i < Math.ceil(SPAN_WAIT_S / 15); i++) {
    if (i) {
      if (clock.now() + 15_000 >= deadline) break;
      await clock.sleep(15_000);
    }
    const taggedBudget = requestBudget();
    if (taggedBudget <= 0) break;
    try {
      if ((await searchSpans(creds, `${base} ((${native}) OR (${otel}))`, since, taggedBudget)).length) return 'tagged';
      const fallbackBudget = requestBudget();
      if (fallbackBudget <= 0) break;
      last = (await searchSpans(creds, base, since, fallbackBudget)).length ? 'untagged' : 'no_spans';
    } catch (e) {
      if (clock.now() >= deadline) break;
      if (!retryable(e)) return 'unknown';
    }
  }
  return last;
}

async function sendMarker(creds, service) {
  const marker = `shipdog-verify-${randomUUID()}`;
  await http(`https://http-intake.logs.${creds.site}/api/v2/logs`, {
    method: 'POST',
    headers: { 'DD-API-KEY': creds.serviceKey, 'Content-Type': 'application/json' },
    body: JSON.stringify([{ ddsource: 'shipdog-verify', service: service || 'shipdog-verify', message: `Shipdog org check ${marker}`, ...(creds.tags ? { ddtags: creds.tags } : {}) }]),
  }, 'sending the org-check log');
  return marker;
}

async function orgName(creds) {
  try {
    const { body } = await http(`https://api.${creds.site}/api/v1/org`, { headers: creds.auth }, 'reading the org');
    const org = (JSON.parse(body).orgs || [])[0];
    return org ? `${org.name} (${org.public_id})` : 'unknown';
  } catch {
    return 'unknown';
  }
}

class Mcp {
  constructor(creds) {
    this.url = `https://mcp.${creds.site}/v1/mcp?toolsets=core,live-debugger`;
    this.headers = { ...creds.auth, 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' };
    this.id = 0;
  }

  async rpc(method, params, notify = false) {
    const body = { jsonrpc: '2.0', method, ...(params ? { params } : {}), ...(notify ? {} : { id: ++this.id }) };
    const { body: text, headers } = await http(this.url, {
      method: 'POST',
      headers: { ...this.headers, ...(this.session ? { 'mcp-session-id': this.session } : {}) },
      body: JSON.stringify(body),
    }, `MCP ${params?.name || method}`, MCP_TIMEOUT_MS);
    if (headers.get('mcp-session-id')) this.session = headers.get('mcp-session-id');
    return notify ? null : parseMcpBody(text);
  }

  async start() {
    await this.rpc('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'shipdog-verify', version: '1.0.0' } });
    await this.rpc('notifications/initialized', null, true);
  }

  async call(name, args) {
    const msg = await this.rpc('tools/call', { name, arguments: { ...args, telemetry: { intent: 'Verify a Shipdog setup with a logpoint' } } });
    return toolPayload(msg);
  }
}

const log = (step, fields) => console.log(JSON.stringify({ step, ...fields }));

// The session whose logpoints must be disabled if the agent kills the script mid-run.
let open = null;
let cleanup = null;

export function disable() {
  if (!cleanup && open) {
    const { mcp, sessionId } = open;
    cleanup = mcp.call('disable_datadog_logpoints', { session_id: sessionId }).then(
      (r) => log('disable', { session_id: sessionId, ok: !r.isError, ...(r.isError ? { reason: r.text.slice(0, 200) } : {}) }),
      (e) => log('disable', { session_id: sessionId, ok: false, reason: e.message.slice(0, 200) }));
  }
  return cleanup || Promise.resolve();
}

async function checkOrg(creds, waitSeconds, service, needsLogs = true) {
  const marker = await sendMarker(creds, service);
  let found;
  try {
    found = await poll(waitSeconds, `"${marker}"`, creds);
  } catch (e) {
    if (e.status !== 403) throw e;
    // Datadog refuses a key pair from two orgs, so a pair refused only log search lacks a logs permission; traces don't need one.
    if (!needsLogs && creds.auth['DD-APPLICATION-KEY']) return { org: await orgName(creds), searchable: false };
    throw new VerifyError(EXIT.org_mismatch, `Log search refused the verifying credentials (HTTP 403): the application key isn't from the org of the API key in ${creds.keySource}, or it can't read logs.`);
  }
  if (found) return { org: await orgName(creds), searchable: true };
  const signedIn = await orgName(creds);
  // Datadog refuses an API key and application key from different orgs, so with that pair the org matches.
  if (creds.auth['DD-APPLICATION-KEY']) return { org: signedIn, searchable: false };
  throw new VerifyError(EXIT.org_mismatch,
    `The service's API key (from ${creds.keySource}) and the verifying credentials point at different orgs: a log sent with ` +
    `the key never showed up when searching as ${signedIn}. Sign in to, or use an application key from, the org that owns the key. ` +
    `If it is that org, these credentials can't see this service's logs (a log restriction or index exclusion), so snapshots would be invisible too.`);
}

async function discover(mcp, opts) {
  for (let i = 1; i <= DISCOVER_TRIES; i++) {
    const d = await mcp.call('discover_datadog_logpoint', { service_name: opts.service, file_path: opts.file });
    const failure = d.isError ? classifyToolError(d.text) : null;
    if (failure && (isRefusal(failure.code) || i === DISCOVER_TRIES)) throw failure;
    const env = failure ? null : pickEnvironment(d.data, opts.env);
    log('discover', { attempt: i, ready: Boolean(env), environments: (d.data?.environments || []).map((e) => e.environment) });
    if (env) return env;
    if (i < DISCOVER_TRIES) await clock.sleep(30_000);
  }
  throw new VerifyError(EXIT.not_reporting, `Live Debugger can't place a logpoint on ${opts.service}${opts.env ? ` in env ${opts.env}` : ''}: send it traffic and recheck DD_SERVICE, DD_ENV, the key and the site.`);
}

async function verify(opts, creds, searchable = true) {
  const mcp = new Mcp(creds);
  await mcp.start();
  const env = await discover(mcp, opts);
  const session = await mcp.call('create_debugger_session', { session_name: 'Shipdog setup check' });
  if (session.isError) throw classifyToolError(session.text);
  const sessionId = session.data?.session_id;
  if (!sessionId) throw new VerifyError(EXIT.error, 'create_debugger_session returned no session_id');
  open = { mcp, sessionId };
  cleanup = null;
  try {
    const where = opts.line ? { logpoint_type: 'line', line_number: opts.line } : { logpoint_type: 'method', method_name: opts.method };
    const lp = await mcp.call('create_datadog_logpoint', {
      service_name: opts.service, environment: env.environment, file_path: opts.file, ...where, session_id: sessionId,
      message_template: 'Shipdog setup check', purpose: 'Verify a Shipdog setup captures a snapshot', expires_minutes: 10,
    });
    if (lp.isError) throw classifyToolError(lp.text);
    const id = lp.data?.logpoint_id;
    if (!id) throw new VerifyError(EXIT.error, 'create_datadog_logpoint returned no logpoint_id');
    log('logpoint', { env: env.environment, logpoint_id: id });
    // Built here, not taken from the response: the server may omit logs_query, and an empty query matches every log.
    const hit = await poll(SNAPSHOT_WAIT_S, `service:"${opts.service}" @debugger.snapshot.probe.id:${id}`, creds);
    if (hit) return { env: env.environment, event: hit.id, message: hit.attributes?.message || '', tags: tagFacts(hit.attributes?.tags) };
    if (!searchable) {
      throw new VerifyError(EXIT.no_snapshot, `No snapshot in ${SNAPSHOT_WAIT_S}s, and the org-check log sent with the service's key (same org) never became searchable either. ` +
        'Either logs from this key are dropped or hidden before search (an index exclusion filter, a log restriction, or the daily quota), ' +
        `or the logpoint never fired: send requests that run ${opts.file}:${opts.line || opts.method} and rerun, and check the log pipeline if it still fails.`);
    }
    throw new VerifyError(EXIT.no_snapshot, `The logpoint never fired in ${SNAPSHOT_WAIT_S}s: send requests that run ${opts.file}:${opts.line || opts.method} and rerun.`);
  } finally {
    await disable();
  }
}

// The snapshot carries the service's tags, so it doubles as the git-tagging and DD_VERSION check.
export function tagFacts(tags = []) {
  const get = (k) => (tags.find((t) => t.startsWith(`${k}:`)) || '').slice(k.length + 1);
  const commit = get('git.commit.sha'), repo = get('git.repository_url').replace(/:\/\/[^/@]*@/, '://'), version = get('version');
  return {
    git: commit && repo ? 'tagged' : 'untagged', commit, repository_url: repo, version,
    version_is_commit: version.length >= 7 && commit.startsWith(version) ? 'yes' : 'no',
  };
}

// Where Live Debugger can't run (Vercel Functions), traces tagged with the commit are the proof instead of a snapshot.
async function traces(opts, creds, org, deadline) {
  const spans = await spanGit(creds, opts.service, opts.env, opts.commit, deadline, opts.since);
  const logDeadline = Math.min(deadline, clock.now() + APP_LOG_WAIT_S * 1000);
  const appLog = await poll(APP_LOG_WAIT_S, `service:"${opts.service}" -source:(dd_debugger OR shipdog-verify)`, creds, logDeadline).catch(() => null);
  const logs = appLog ? 'seen' : 'none';
  log('traces', { span_git: spans, logs });
  if (spans === 'tagged') {
    console.log(`SHIPDOG_VERIFY status=traced service=${opts.service} env=${opts.env} org="${org}" commit=${opts.commit || '*'} logs=${logs} span_git=tagged`);
    return EXIT.verified;
  }
  if (spans === 'untagged') throw new VerifyError(EXIT.untagged, `spans from ${opts.service} in env ${opts.env} arrived without ${opts.commit ? `commit ${opts.commit}` : 'a commit'} and repository URL: fix DD_GIT_COMMIT_SHA and DD_GIT_REPOSITORY_URL and rerun`);
  if (spans === 'no_spans') {
    const window = opts.since ? `since ${opts.since}` : 'in the last 15 minutes';
    throw new VerifyError(EXIT.not_reporting, `no spans from ${opts.service} in env ${opts.env} ${window}: send it requests and recheck DD_SERVICE, DD_ENV, the key and the site`);
  }
  throw new VerifyError(EXIT.error, "these credentials can't search spans");
}

export async function main(argv = process.argv.slice(2), env = process.env, cwd = process.cwd()) {
  const deadline = clock.now() + RUN_BUDGET_S * 1000;
  let opts = {};
  try {
    opts = parseArgs(argv);
    const creds = loadCredentials(opts, env, cwd);
    if (opts.command === 'marker') {
      const marker = await sendMarker(creds, opts.service);
      log('marker', { marker, site: creds.site, key_source: creds.keySource });
      console.log(`SHIPDOG_MARKER ${marker} (search logs for "${marker}"; nothing within 2 minutes means you're signed in to another org)`);
      return EXIT.verified;
    }
    if (!creds.auth) throw new VerifyError(EXIT.usage, 'set DD_ACCESS_TOKEN, or DD_APP_KEY with DD_API_KEY, to verify');
    const { org, searchable } = await checkOrg(creds, opts.orgWait, opts.service, opts.command !== 'traces');
    log('org', { status: 'match', org, logs_searchable: searchable });
    if (opts.command === 'traces') return await traces(opts, creds, org, deadline);
    const r = await verify(opts, creds, searchable);
    log('snapshot', { event_id: r.event, message: r.message.slice(0, 160), ...r.tags });
    // Snapshots and the org-check marker are logs too, so app logs are everything else from the service.
    const appLog = await poll(APP_LOG_WAIT_S, `service:"${opts.service}" -source:(dd_debugger OR shipdog-verify)`, creds).catch(() => null);
    const t = r.tags, logs = appLog ? 'seen' : 'none';
    log('app_logs', { logs });
    const spans = await spanGit(creds, opts.service, r.env, t.commit, deadline);
    log('span_git', { span_git: spans });
    console.log(`SHIPDOG_VERIFY status=verified service=${opts.service} env=${r.env} org="${org}" event=${r.event} logs=${logs} git=${t.git} commit=${t.commit || '-'} version=${t.version || '-'} version_is_commit=${t.version_is_commit} span_git=${spans}`);
    return EXIT.verified;
  } catch (e) {
    const code = e instanceof VerifyError ? e.code : EXIT.error;
    const status = Object.keys(EXIT).find((k) => EXIT[k] === code);
    console.log(`SHIPDOG_VERIFY status=${status} service=${opts.service || ''} reason="${String(e.message).replace(/"/g, "'")}"`);
    return code;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  for (const signal of ['SIGINT', 'SIGTERM']) {
    process.once(signal, () => disable().finally(() => process.exit(EXIT.error)));
  }
  main().then((code) => process.exit(code));
}
