'use strict';

// Tests for the npx launcher. Fake uvx and pipx executables go on a PATH that
// holds nothing else, so a real uvx or pipx on this machine cannot interfere.
// The fakes are Python scripts (on Windows, wrapped in a console-script .exe),
// so these tests need Python 3. Set TENDMEM_TEST_PYTHON to choose one.

const test = require('node:test');
const assert = require('node:assert/strict');
const childProcess = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const NPM_DIR = path.resolve(__dirname, '..');
const LAUNCHER = path.join(NPM_DIR, 'bin', 'tendmem.js');
const FIXTURES = path.join(__dirname, 'fixtures');
const FAKE = path.join(FIXTURES, 'fake_runner.py');
const PKG = JSON.parse(fs.readFileSync(path.join(NPM_DIR, 'package.json'), 'utf8'));
const SPEC = `tendmemory==${PKG.tendmemory.pythonVersion}`;
const WIN = process.platform === 'win32';

function findPython() {
  const candidates = process.env.TENDMEM_TEST_PYTHON
    ? [process.env.TENDMEM_TEST_PYTHON]
    : ['python3', 'python'];
  for (const cmd of candidates) {
    const r = childProcess.spawnSync(cmd, ['-c', 'import sys; print(sys.executable)'], {
      encoding: 'utf8',
    });
    const exe = r.status === 0 ? r.stdout.trim() : '';
    if (exe && fs.existsSync(exe)) return exe;
  }
  throw new Error('the launcher tests need Python 3; set TENDMEM_TEST_PYTHON');
}

const PYTHON = findPython();

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'tendmem-npx-'));
}

// Put a fake runner called `name` into `dir`.
function makeFake(dir, name) {
  if (WIN) {
    const r = childProcess.spawnSync(PYTHON, [path.join(FIXTURES, 'make_fake_exe.py'), dir, name], {
      encoding: 'utf8',
    });
    assert.equal(r.status, 0, `building fake ${name}.exe failed: ${r.stderr}`);
  } else {
    const file = path.join(dir, name);
    const q = (s) => `'${s.replace(/'/g, `'\\''`)}'`;
    fs.writeFileSync(file, `#!/bin/sh\nFAKE_NAME=${name} exec ${q(PYTHON)} ${q(FAKE)} "$@"\n`);
    fs.chmodSync(file, 0o755);
  }
}

// An environment whose PATH is only `dirs`. On Windows the existing key
// ("Path") is replaced rather than a second "PATH" added.
function envWithPath(dirs, extra) {
  const env = {};
  for (const [k, v] of Object.entries(process.env)) {
    if (k.toUpperCase() !== 'PATH') env[k] = v;
  }
  env[WIN ? 'Path' : 'PATH'] = dirs.join(path.delimiter);
  return Object.assign(env, extra);
}

function setup({ uvx = false, pipx = false } = {}) {
  const bin = tempDir();
  if (uvx) makeFake(bin, 'uvx');
  if (pipx) makeFake(bin, 'pipx');
  const record = path.join(tempDir(), 'record.jsonl');
  return { bin, record };
}

function runLauncher(ctx, args, { input = '', exit = 0, extraEnv = {} } = {}) {
  const env = envWithPath([ctx.bin], {
    FAKE_RECORD: ctx.record,
    FAKE_EXIT: String(exit),
    ...extraEnv,
  });
  return childProcess.spawnSync(process.execPath, [LAUNCHER, ...args], { env, input });
}

function records(ctx) {
  if (!fs.existsSync(ctx.record)) return [];
  return fs
    .readFileSync(ctx.record, 'utf8')
    .split('\n')
    .filter(Boolean)
    .map((line) => JSON.parse(line));
}

// Arguments that a shell or cmd.exe would mangle if the launcher went through one.
const TRICKY_ARGS = [
  'plain',
  'with space',
  '  leading and trailing  ',
  'quote"inside',
  '"wrapped in quotes"',
  "single 'quotes'",
  'trailing backslash\\',
  'trailing backslash and space\\ ',
  'back\\\\"slash quote',
  'C:\\Program Files\\x\\',
  '',
  '&|<>^()',
  '%PATH%',
  '!PATH!',
  '$HOME `id` $(id)',
  '*?[a]',
  'tab\there',
  'new\nline',
  'unicode \u00e9\u4e2d',
  '--from',
  '--spec',
  '--',
  '-h',
];

test('uvx: argv passes through unchanged, after the pinned --from', () => {
  const ctx = setup({ uvx: true });
  const r = runLauncher(ctx, TRICKY_ARGS);
  assert.equal(r.status, 0, String(r.stderr));
  const recs = records(ctx);
  assert.equal(recs.length, 1);
  assert.equal(recs[0].name, 'uvx');
  assert.deepEqual(recs[0].argv, ['--from', SPEC, 'tendmem', ...TRICKY_ARGS]);
});

test('pipx: argv passes through unchanged, after run --spec', () => {
  const ctx = setup({ pipx: true });
  const r = runLauncher(ctx, TRICKY_ARGS);
  assert.equal(r.status, 0, String(r.stderr));
  const recs = records(ctx);
  assert.equal(recs.length, 1);
  assert.equal(recs[0].name, 'pipx');
  assert.deepEqual(recs[0].argv, ['run', '--spec', SPEC, 'tendmem', ...TRICKY_ARGS]);
});

test('no arguments passes no arguments', () => {
  const ctx = setup({ uvx: true });
  const r = runLauncher(ctx, []);
  assert.equal(r.status, 0, String(r.stderr));
  assert.deepEqual(records(ctx)[0].argv, ['--from', SPEC, 'tendmem']);
});

test('exit codes pass through', () => {
  const ctx = setup({ uvx: true });
  for (const code of [0, 1, 2, 3, 42, 127, 255]) {
    const r = runLauncher(ctx, ['x'], { exit: code });
    assert.equal(r.status, code, `exit ${code}: ${r.stderr}`);
  }
});

test('stdin reaches the child and stdout and stderr come back unchanged', () => {
  const ctx = setup({ uvx: true });
  const input = Buffer.from('line one\nline two\r\n\u0000binary\u00ff end', 'latin1');
  const r = runLauncher(ctx, ['capture'], { input });
  assert.equal(r.status, 0, String(r.stderr));
  assert.deepEqual(r.stdout, input);
  assert.match(String(r.stderr), /^fake-runner-stderr\r?\n$/);
  assert.equal(records(ctx)[0].stdin_len, input.length);
});

test('uvx is preferred when both are on PATH', () => {
  const ctx = setup({ uvx: true, pipx: true });
  const r = runLauncher(ctx, ['--version']);
  assert.equal(r.status, 0, String(r.stderr));
  assert.deepEqual(records(ctx).map((x) => x.name), ['uvx']);
});

test('uvx earlier on PATH wins over pipx earlier on PATH', () => {
  // Order is by tool, not by PATH position: pipx first on PATH still loses.
  const pipxDir = tempDir();
  makeFake(pipxDir, 'pipx');
  const uvxDir = tempDir();
  makeFake(uvxDir, 'uvx');
  const record = path.join(tempDir(), 'record.jsonl');
  const env = envWithPath([pipxDir, uvxDir], { FAKE_RECORD: record, FAKE_EXIT: '0' });
  const r = childProcess.spawnSync(process.execPath, [LAUNCHER, 'x'], { env, input: '' });
  assert.equal(r.status, 0, String(r.stderr));
  assert.deepEqual(records({ record }).map((x) => x.name), ['uvx']);
});

test('falls back to pipx when uvx is absent', () => {
  const ctx = setup({ pipx: true });
  const r = runLauncher(ctx, ['recall', 'x']);
  assert.equal(r.status, 0, String(r.stderr));
  assert.deepEqual(records(ctx).map((x) => x.name), ['pipx']);
});

test('neither found: install instructions on stderr, exit 127, nothing run', () => {
  const ctx = setup();
  const r = runLauncher(ctx, ['recall']);
  assert.equal(r.status, 127);
  assert.equal(String(r.stdout), '');
  const err = String(r.stderr);
  assert.match(err, /neither uvx nor pipx was found on PATH/);
  assert.ok(err.includes(SPEC), err);
  assert.match(err, /https:\/\/docs\.astral\.sh\/uv\//);
  assert.match(err, /https:\/\/pipx\.pypa\.io\//);
  assert.doesNotMatch(err, /curl|\| *sh|iex|Invoke-WebRequest/i);
  assert.deepEqual(records(ctx), []);
});

test('a non-executable file named uvx is not used (POSIX)', { skip: WIN }, () => {
  const ctx = setup();
  fs.writeFileSync(path.join(ctx.bin, 'uvx'), '#!/bin/sh\nexit 0\n', { mode: 0o644 });
  const r = runLauncher(ctx, []);
  assert.equal(r.status, 127);
});

test('a .cmd or .bat runner is reported, never run (Windows)', { skip: !WIN }, () => {
  const ctx = setup();
  const marker = path.join(ctx.bin, 'ran.txt');
  fs.writeFileSync(path.join(ctx.bin, 'uvx.cmd'), `@echo off\r\necho ran> "${marker}"\r\n`);
  fs.writeFileSync(path.join(ctx.bin, 'pipx.bat'), `@echo off\r\necho ran> "${marker}"\r\n`);
  const r = runLauncher(ctx, ['x']);
  assert.equal(r.status, 127);
  const err = String(r.stderr);
  assert.ok(err.includes('uvx.cmd') && err.includes('pipx.bat'), err);
  assert.equal(fs.existsSync(marker), false);
});

test('SIGTERM is forwarded and the launcher dies from it (POSIX)', { skip: WIN }, async () => {
  const ctx = setup({ uvx: true });
  const env = envWithPath([ctx.bin], { FAKE_RECORD: ctx.record, FAKE_WAIT: '1' });
  const child = childProcess.spawn(process.execPath, [LAUNCHER, 'wait'], {
    env,
    stdio: ['ignore', 'pipe', 'inherit'],
  });
  await new Promise((resolve, reject) => {
    child.stdout.on('data', (d) => {
      if (String(d).includes('ready')) resolve();
    });
    child.on('exit', () => reject(new Error('launcher exited before the fake was ready')));
  });
  const exited = new Promise((resolve) => child.on('exit', (code, signal) => resolve({ code, signal })));
  child.kill('SIGTERM');
  const result = await exited;
  assert.equal(result.signal, 'SIGTERM');
  assert.deepEqual(records(ctx).map((x) => x.signal), ['SIGTERM']);
});

test('package.json: no dependencies, no install scripts, files allowlist', () => {
  for (const key of ['dependencies', 'optionalDependencies', 'peerDependencies', 'bundleDependencies', 'bundledDependencies', 'devDependencies']) {
    assert.equal(PKG[key], undefined, `package.json must not declare ${key}`);
  }
  const lifecycle = ['preinstall', 'install', 'postinstall', 'prepare', 'preprepare', 'postprepare', 'prepublish', 'prepublishOnly', 'prepack', 'postpack', 'dependencies'];
  for (const key of lifecycle) {
    assert.equal((PKG.scripts || {})[key], undefined, `package.json must not have a ${key} script`);
  }
  assert.deepEqual(Object.keys(PKG.scripts || {}), ['test']);
  assert.deepEqual(PKG.bin, { tendmem: 'bin/tendmem.js' });
  assert.deepEqual(PKG.files, ['bin/tendmem.js']);
  assert.equal(fs.existsSync(path.join(NPM_DIR, 'binding.gyp')), false);
});

test('the launcher spawns without a shell', () => {
  const src = fs.readFileSync(LAUNCHER, 'utf8');
  assert.doesNotMatch(src, /shell\s*:\s*[^\s]/);
  assert.match(src, /spawn\(file, args, \{ stdio: 'inherit', env \}\)/);
  assert.doesNotMatch(src, /\bexec(Sync)?\(/);
});
