'use strict';

// Tests for the npx launcher. Fake uvx executables go on a PATH that holds
// nothing else, so a real uvx on this machine cannot interfere. The fakes are
// Python scripts (on Windows, wrapped in a console-script .exe), so these
// tests need Python 3. Set TENDMEM_TEST_PYTHON to choose one.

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
const PREFIX = ['--no-config', '--from', SPEC, 'tendmem'];

function findPython() {
  const candidates = process.env.TENDMEM_TEST_PYTHON
    ? [process.env.TENDMEM_TEST_PYTHON]
    : ['python3', 'python'];
  for (const cmd of candidates) {
    const r = childProcess.spawnSync(cmd, ['-c', 'import sys; print(sys.executable)'], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    const exe = r.status === 0 ? r.stdout.trim() : '';
    if (exe && fs.existsSync(exe)) return exe;
  }
  throw new Error('the launcher tests need Python 3; set TENDMEM_TEST_PYTHON');
}

const PYTHON = findPython();

function tempDir() {
  return fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'tendmem-npx-')));
}

// Put a fake runner called `name` into `dir`.
function makeFake(dir, name = 'uvx') {
  fs.mkdirSync(dir, { recursive: true });
  if (WIN) {
    const r = childProcess.spawnSync(PYTHON, [path.join(FIXTURES, 'make_fake_exe.py'), dir, name], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    assert.equal(r.status, 0, `building fake ${name}.exe failed: ${r.stderr}`);
  } else {
    const file = path.join(dir, name);
    const q = (s) => `'${s.replace(/'/g, `'\\''`)}'`;
    fs.writeFileSync(
      file,
      `#!/bin/sh\nFAKE_NAME=${name} FAKE_WHERE=${q(file)} exec ${q(PYTHON)} ${q(FAKE)} "$@"\n`,
    );
    fs.chmodSync(file, 0o755);
  }
  return path.join(dir, WIN ? `${name}.exe` : name);
}

// An environment whose PATH is only `dirs`. On Windows the existing key
// ("Path") is replaced rather than a second "PATH" added.
function envWithPath(dirs, extra) {
  const env = {};
  for (const [k, v] of Object.entries(process.env)) {
    if (k.toUpperCase() !== 'PATH' && !k.startsWith('FAKE_')) env[k] = v;
  }
  env[WIN ? 'Path' : 'PATH'] = dirs.join(path.delimiter);
  return Object.assign(env, extra);
}

function setup({ uvx = true } = {}) {
  const bin = tempDir();
  const exe = uvx ? makeFake(bin) : null;
  const record = path.join(tempDir(), 'record.jsonl');
  return { bin, exe, record, path: [bin], cwd: undefined };
}

function runLauncher(ctx, args, { input = '', exit = 0, extraEnv = {} } = {}) {
  const env = envWithPath(ctx.path, {
    FAKE_RECORD: ctx.record,
    FAKE_EXIT: String(exit),
    ...extraEnv,
  });
  return childProcess.spawnSync(process.execPath, [LAUNCHER, ...args], { env, input, cwd: ctx.cwd });
}

function records(ctx) {
  if (!fs.existsSync(ctx.record)) return [];
  return fs
    .readFileSync(ctx.record, 'utf8')
    .split('\n')
    .filter(Boolean)
    .map((line) => JSON.parse(line));
}

const same = (a, b) => path.resolve(a).toLowerCase() === path.resolve(b).toLowerCase();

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
  const ctx = setup();
  const r = runLauncher(ctx, TRICKY_ARGS);
  assert.equal(r.status, 0, String(r.stderr));
  const recs = records(ctx);
  assert.equal(recs.length, 1);
  assert.equal(recs[0].name, 'uvx');
  assert.deepEqual(recs[0].argv, [...PREFIX, ...TRICKY_ARGS]);
});

test('no arguments passes no arguments', () => {
  const ctx = setup();
  const r = runLauncher(ctx, []);
  assert.equal(r.status, 0, String(r.stderr));
  assert.deepEqual(records(ctx)[0].argv, PREFIX);
});

test('exit codes pass through', () => {
  const ctx = setup();
  for (const code of [0, 1, 2, 3, 42, 127, 255]) {
    const r = runLauncher(ctx, ['x'], { exit: code });
    assert.equal(r.status, code, `exit ${code}: ${r.stderr}`);
  }
});

test('stdin reaches the child and stdout and stderr come back unchanged', () => {
  const ctx = setup();
  const input = Buffer.from('line one\nline two\r\n\u0000binary\u00ff end', 'latin1');
  const r = runLauncher(ctx, ['capture'], { input });
  assert.equal(r.status, 0, String(r.stderr));
  assert.deepEqual(r.stdout, input);
  assert.match(String(r.stderr), /^fake-runner-stderr\r?\n$/);
  assert.equal(records(ctx)[0].stdin_len, input.length);
});

test('a pipx on PATH is never used', () => {
  const ctx = setup({ uvx: false });
  makeFake(ctx.bin, 'pipx');
  const r = runLauncher(ctx, ['x']);
  assert.equal(r.status, 127);
  assert.deepEqual(records(ctx), []);
});

test('uvx missing: install instructions for uv on stderr, exit 127, nothing run', () => {
  const ctx = setup({ uvx: false });
  const r = runLauncher(ctx, ['recall']);
  assert.equal(r.status, 127);
  assert.equal(String(r.stdout), '');
  const err = String(r.stderr);
  assert.match(err, /uvx was not found on PATH/);
  assert.ok(err.includes(SPEC), err);
  assert.match(err, /https:\/\/docs\.astral\.sh\/uv\//);
  assert.doesNotMatch(err, /pipx/);
  assert.doesNotMatch(err, /curl|\| *sh|iex|Invoke-WebRequest/i);
  assert.deepEqual(records(ctx), []);
});

// A git checkout the user runs npx from. It plants uvx in every place a
// checkout controls: its root, a subdirectory, a tools directory beside the
// current one (as direnv's PATH_add would put on PATH), node_modules/.bin
// (which npx prepends to PATH) and a relative PATH entry.
function hijackSetup() {
  const ctx = setup();
  const project = tempDir();
  const sub = path.join(project, 'sub');
  fs.mkdirSync(path.join(project, '.git'));
  const planted = [
    makeFake(path.join(project, 'node_modules', '.bin')),
    makeFake(project),
    makeFake(path.join(project, 'tools')),
    makeFake(sub),
  ];
  return { ctx, project, sub, planted };
}

test('PATH: uvx planted in the project, its parents, node_modules/.bin or a relative entry is skipped', () => {
  const { ctx, project, sub } = hijackSetup();
  ctx.cwd = sub;
  ctx.path = [
    path.join(project, 'node_modules', '.bin'), // npx prepends this
    '.', // relative: would be sub/uvx
    '', // empty: the current directory on POSIX
    'tools', // relative
    project, // a parent of the current directory
    sub, // the current directory itself
    path.join(project, 'tools'), // beside the current directory, inside the checkout
    ctx.bin, // the real one, last
  ];
  const r = runLauncher(ctx, ['x']);
  assert.equal(r.status, 0, String(r.stderr));
  const recs = records(ctx);
  assert.equal(recs.length, 1);
  assert.ok(same(recs[0].where, ctx.exe), `ran ${recs[0].where}, expected ${ctx.exe}`);
});

test('PATH: a uvx inside the current directory is skipped', () => {
  const { ctx, project } = hijackSetup();
  ctx.cwd = project;
  ctx.path = [path.join(project, 'tools'), ctx.bin];
  const r = runLauncher(ctx, ['x']);
  assert.equal(r.status, 0, String(r.stderr));
  assert.ok(same(records(ctx)[0].where, ctx.exe));
});

test('PATH: any node_modules/.bin is skipped, even outside the project', () => {
  const ctx = setup();
  const other = tempDir();
  makeFake(path.join(other, 'node_modules', '.bin'));
  ctx.path = [path.join(other, 'node_modules', '.bin'), ctx.bin];
  const r = runLauncher(ctx, ['x']);
  assert.equal(r.status, 0, String(r.stderr));
  assert.ok(same(records(ctx)[0].where, ctx.exe));
});

test('PATH: only planted copies means exit 127, each listed with its reason', () => {
  const { ctx, project, sub } = hijackSetup();
  ctx.cwd = sub;
  ctx.path = [path.join(project, 'node_modules', '.bin'), '.', project, path.join(project, 'tools')];
  const r = runLauncher(ctx, ['x']);
  assert.equal(r.status, 127);
  const err = String(r.stderr);
  assert.match(err, /node_modules\/\.bin/);
  assert.match(err, /relative entry/);
  assert.match(err, /current directory or one of its parents/);
  assert.match(err, /inside the current checkout/);
  assert.deepEqual(records(ctx), []);
});

test('PATH: outside a checkout, a directory beside the current one is used', () => {
  const ctx = setup({ uvx: false });
  const parent = tempDir();
  const sub = path.join(parent, 'sub');
  fs.mkdirSync(sub);
  const exe = makeFake(path.join(parent, 'bin'));
  ctx.cwd = sub;
  ctx.path = [path.join(parent, 'bin')];
  const r = runLauncher(ctx, ['x']);
  assert.equal(r.status, 0, String(r.stderr));
  assert.ok(same(records(ctx)[0].where, exe));
});

test('a non-executable file named uvx is not used (POSIX)', { skip: WIN }, () => {
  const ctx = setup({ uvx: false });
  fs.writeFileSync(path.join(ctx.bin, 'uvx'), '#!/bin/sh\nexit 0\n', { mode: 0o644 });
  const r = runLauncher(ctx, []);
  assert.equal(r.status, 127);
});

test('a .cmd or .bat uvx is reported, never run (Windows)', { skip: !WIN }, () => {
  const ctx = setup({ uvx: false });
  const marker = path.join(ctx.bin, 'ran.txt');
  fs.writeFileSync(path.join(ctx.bin, 'uvx.cmd'), `@echo off\r\necho ran> "${marker}"\r\n`);
  fs.writeFileSync(path.join(ctx.bin, 'uvx.bat'), `@echo off\r\necho ran> "${marker}"\r\n`);
  const r = runLauncher(ctx, ['x']);
  assert.equal(r.status, 127);
  const err = String(r.stderr);
  assert.ok(err.includes('uvx.cmd') && err.includes('uvx.bat'), err);
  assert.equal(fs.existsSync(marker), false);
});

test('SIGTERM is forwarded and the launcher dies from it (POSIX)', { skip: WIN }, async () => {
  const ctx = setup();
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
  assert.deepEqual(PKG.files, ['bin/tendmem.js', 'LICENSE', 'NOTICE']);
  assert.equal(fs.existsSync(path.join(NPM_DIR, 'binding.gyp')), false);
});

function npmCli(name) {
  const dir = path.dirname(process.execPath);
  for (const candidate of [
    path.join(dir, 'node_modules', 'npm', 'bin', name),
    path.join(dir, '..', 'lib', 'node_modules', 'npm', 'bin', name),
    path.join(dir, '..', 'share', 'nodejs', 'npm', 'bin', name), // Debian's packaged npm
  ]) {
    if (fs.existsSync(candidate)) return candidate;
  }
  throw new Error(`cannot find npm's ${name} next to ${process.execPath}`);
}

function npm(args, opts = {}) {
  return childProcess.spawnSync(process.execPath, [npmCli('npm-cli.js'), ...args], {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
    ...opts,
  });
}

test('the tarball holds the launcher, package.json, README, LICENSE and NOTICE', () => {
  const r = npm(['pack', '--dry-run', '--json'], { cwd: NPM_DIR });
  assert.equal(r.status, 0, r.stderr);
  const files = JSON.parse(r.stdout)[0].files.map((f) => f.path).sort();
  assert.deepEqual(files, ['LICENSE', 'NOTICE', 'README.md', 'bin/tendmem.js', 'package.json']);
});

test('LICENSE and NOTICE match the repository root copies', () => {
  for (const name of ['LICENSE', 'NOTICE']) {
    const here = fs.readFileSync(path.join(NPM_DIR, name));
    const root = fs.readFileSync(path.join(NPM_DIR, '..', name));
    assert.ok(here.equals(root), `npm/${name} differs from ${name}; copy it again`);
  }
});

// Runs the real npx against a locally packed tarball, so the arguments cross
// every boundary a user's do: npx, npm exec, the generated bin shim (a .cmd
// file through cmd.exe on Windows), then the launcher. The test runner calls
// npx-cli.js directly with an argument array, so no shell of the test's own is
// involved; the user's own shell is a further boundary not covered here.
const NPX_SAFE_ARGS = ['plain', 'with space', 'trailing backslash\\', 'unicode \u00e9', '--from', '-h'];
const NPX_RISKY_ARGS = ['quote"inside', '', '&|<>^()', '%PATH%', '!PATH!', '$HOME', 'new\nline', 'tab\there'];

function npxRun(args) {
  const work = tempDir();
  const pack = npm(['pack', '--pack-destination', work], { cwd: NPM_DIR });
  assert.equal(pack.status, 0, pack.stderr);
  const tarball = path.join(work, pack.stdout.trim().split('\n').pop());
  const ctx = setup();
  // npm exec runs the bin through `sh` on POSIX, so /bin has to be on PATH.
  // The fake uvx comes first, so a real uvx elsewhere cannot win.
  const dirs = [ctx.bin, path.dirname(process.execPath)];
  if (!WIN) dirs.push('/bin');
  const env = envWithPath(dirs, {
    FAKE_RECORD: ctx.record,
    FAKE_EXIT: '7',
    npm_config_cache: path.join(work, 'cache'),
    npm_config_update_notifier: 'false',
    npm_config_fund: 'false',
    npm_config_audit: 'false',
  });
  const r = childProcess.spawnSync(
    process.execPath,
    [npmCli('npx-cli.js'), '--yes', '--prefer-offline', '--package', tarball, '--', 'tendmem', ...args],
    { env, cwd: work, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 120000 },
  );
  return { r, recs: records(ctx) };
}

test('through the real npx: plain arguments and the exit code arrive unchanged', () => {
  const { r, recs } = npxRun(NPX_SAFE_ARGS);
  assert.equal(r.status, 7, `${r.stdout}\n${r.stderr}`);
  assert.equal(recs.length, 1, r.stderr);
  assert.deepEqual(recs[0].argv, [...PREFIX, ...NPX_SAFE_ARGS]);
});

// What npx does to special characters is outside the launcher's control. This
// test pins the current behaviour so a change is noticed, and the README
// documents it. Each argument is run alone so one cannot disturb another.
test('through the real npx: special characters (documented behaviour)', (t) => {
  const changed = [];
  for (const arg of NPX_RISKY_ARGS) {
    const { r, recs } = npxRun(['before', arg, 'after']);
    const got = recs.length === 1 ? recs[0].argv.slice(PREFIX.length) : null;
    const ok = r.status === 7 && got && got.length === 3 && got[1] === arg;
    t.diagnostic(`${JSON.stringify(arg)} -> ${ok ? 'unchanged' : JSON.stringify(got)} (exit ${r.status})`);
    if (!ok) changed.push(arg);
  }
  const expected = EXPECTED_NPX_CHANGES[process.platform] || [];
  assert.deepEqual(changed, expected);
});

// Arguments that npx itself changes or drops, per platform, as observed.
const EXPECTED_NPX_CHANGES = {
  // cmd.exe ends the command at the newline when it runs npm's tendmem.cmd shim,
  // so the rest of that argument and everything after it is lost.
  win32: ['new\nline'],
  linux: [],
  darwin: [],
};
