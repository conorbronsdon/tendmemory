#!/usr/bin/env node
// Thin launcher for the tendmemory Python package.
//
// It contains no tendmemory logic. It finds uvx and runs the published Python
// package at the version pinned in package.json:
//
//   uvx --no-config --from tendmemory==<version> tendmem <args>
//
// Arguments, stdin, stdout, stderr and the exit code pass through unchanged.
// It never installs anything.
//
// There is deliberately no pipx fallback: `pipx run` runs a `tendmem` from a
// `__pypackages__` directory under the current directory before it looks at
// the requested spec, and has no option to turn that off. Run from inside an
// untrusted checkout, that would run the checkout's code.
'use strict';

const childProcess = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const pkg = require('../package.json');

const PYTHON_VERSION = pkg.tendmemory.pythonVersion;
const SPEC = `tendmemory==${PYTHON_VERSION}`;

// Exit code when uvx is not found, as a shell does for "command not found".
const EXIT_NOT_FOUND = 127;

// --no-config: ignore uv.toml and pyproject.toml found in the current
// directory or its parents, so a checkout cannot redirect the package index.
// UV_* environment variables still apply.
const uvxArgs = (rest) => ['--no-config', '--from', SPEC, 'tendmem', ...rest];

const WIN = process.platform === 'win32';

function rawPath(env) {
  // Windows keeps the variable as "Path"; look it up without regard to case there.
  if (WIN) {
    const key = Object.keys(env).find((k) => k.toUpperCase() === 'PATH');
    return key === undefined ? '' : env[key];
  }
  return env.PATH || '';
}

function canonical(p) {
  let resolved = path.resolve(p);
  try {
    resolved = fs.realpathSync.native(resolved);
  } catch {
    // Keep the lexical path for a directory that does not exist.
  }
  return WIN ? resolved.toLowerCase() : resolved;
}

function isInside(child, parent) {
  const rel = path.relative(parent, child);
  return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel));
}

function isFilesystemRoot(p) {
  return path.dirname(p) === p;
}

// The checkout the current directory is in: the nearest directory, from the
// current one upwards, that holds a .git entry. Null if there is none.
function checkoutRoot(cwd) {
  for (let dir = cwd; ; dir = path.dirname(dir)) {
    if (fs.existsSync(path.join(dir, '.git'))) return dir;
    if (isFilesystemRoot(dir)) return null;
  }
}

// Directories whose whole subtree counts as untrusted: the current directory
// and the checkout around it. The home directory and a filesystem root are
// never treated that way, or ~/.local/bin and /usr/bin would be refused.
function untrustedTrees(cwd) {
  const home = canonical(require('node:os').homedir());
  const trees = [cwd, checkoutRoot(cwd)].filter(
    (t) => t !== null && t !== home && !isFilesystemRoot(t),
  );
  return [...new Set(trees)];
}

// Why a PATH entry is not searched, or null if it is.
//
// The launcher may be started from inside a project it should not trust
// (npx also prepends that project's node_modules/.bin, and tools such as
// direnv add a project's bin directory), so it only looks in absolute
// directories that are not the current directory or one of its parents, and
// not inside the current directory or the checkout it belongs to.
function rejectReason(dir, cwd) {
  if (dir === '') return 'empty entry';
  if (!path.isAbsolute(dir)) return 'relative entry';
  const parts = path.normalize(dir).split(/[\\/]+/).map((s) => (WIN ? s.toLowerCase() : s));
  for (let i = 0; i + 1 < parts.length; i++) {
    if (parts[i] === 'node_modules' && parts[i + 1] === '.bin') return 'node_modules/.bin';
  }
  const d = canonical(dir);
  if (isInside(cwd, d)) return 'current directory or one of its parents';
  for (const tree of untrustedTrees(cwd)) {
    if (isInside(d, tree)) {
      return tree === cwd ? 'inside the current directory' : 'inside the current checkout';
    }
  }
  return null;
}

function isFile(p) {
  try {
    return fs.statSync(p).isFile();
  } catch {
    return false;
  }
}

function isExecutable(p) {
  if (!isFile(p)) return false;
  try {
    fs.accessSync(p, fs.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

// Returns { found, skipped: [{ path, reason }] }.
//
// On Windows only .exe and .com files are used. A .cmd or .bat file would
// have to run through cmd.exe, which re-parses the arguments (%VAR%, ^, &, "),
// so arguments could not pass through unchanged. Such files are reported, not run.
function findUvx(env, cwd = process.cwd()) {
  const here = canonical(cwd);
  const skipped = [];
  for (const dir of rawPath(env).split(path.delimiter)) {
    const names = WIN ? ['uvx.exe', 'uvx.com', 'uvx.cmd', 'uvx.bat'] : ['uvx'];
    const present = names
      .map((n) => path.join(dir || '.', n))
      .filter((p) => (WIN ? isFile(p) : isExecutable(p)));
    if (present.length === 0) continue;
    const reason = rejectReason(dir, here);
    for (const candidate of present) {
      if (reason) {
        skipped.push({ path: candidate, reason });
      } else if (WIN && /\.(cmd|bat)$/i.test(candidate)) {
        skipped.push({ path: candidate, reason: '.cmd/.bat cannot receive arguments unchanged' });
      } else {
        return { found: candidate, skipped };
      }
    }
  }
  return { found: null, skipped };
}

function missingMessage(skipped) {
  const lines = [
    'tendmem: uvx was not found on PATH.',
    '',
    `This npm package is a launcher. It runs the Python package ${SPEC}`,
    'through uvx, which comes with uv, and it does not install uv for you.',
    '',
    'Install uv, then run the command again:',
    '  https://docs.astral.sh/uv/getting-started/installation/',
  ];
  if (skipped.length > 0) {
    lines.push(
      '',
      'These were found but not used:',
      ...skipped.map((s) => `  ${s.path} (${s.reason})`),
    );
  }
  return lines.join('\n') + '\n';
}

function run(argv, env) {
  const { found, skipped } = findUvx(env);
  if (!found) {
    process.stderr.write(missingMessage(skipped));
    process.exitCode = EXIT_NOT_FOUND;
    return null;
  }
  return launch(found, uvxArgs(argv), env);
}

function launch(file, args, env) {
  // There is no shell here. Node quotes each argument for the target, so
  // spaces, quotes and empty strings reach tendmem as separate, unchanged
  // arguments.
  const child = childProcess.spawn(file, args, { stdio: 'inherit', env });

  const forwarded = WIN
    ? ['SIGINT', 'SIGBREAK']
    : ['SIGINT', 'SIGTERM', 'SIGHUP', 'SIGQUIT', 'SIGUSR1', 'SIGUSR2'];
  const handlers = new Map();
  for (const sig of forwarded) {
    const handler = () => {
      // On Windows, Ctrl+C and Ctrl+Break already reach every process on the
      // console, and child.kill() would terminate the child outright. So the
      // launcher only stays alive to report the child's exit code.
      if (!WIN) {
        try {
          child.kill(sig);
        } catch {
          // The child has already exited.
        }
      }
    };
    handlers.set(sig, handler);
    process.on(sig, handler);
  }

  child.on('error', (err) => {
    process.stderr.write(`tendmem: could not start ${file}: ${err.message}\n`);
    process.exitCode = EXIT_NOT_FOUND;
  });

  child.on('exit', (code, signal) => {
    for (const [sig, handler] of handlers) process.removeListener(sig, handler);
    if (signal) {
      // Die from the same signal, so the caller sees what the child saw.
      process.kill(process.pid, signal);
      // If that signal does not end the process, fall back to the shell convention.
      const num = require('node:os').constants.signals[signal] || 0;
      setTimeout(() => process.exit(128 + num), 100);
      return;
    }
    process.exit(code === null ? 1 : code);
  });
  return child;
}

if (require.main === module) {
  run(process.argv.slice(2), process.env);
}

module.exports = { findUvx, rejectReason, missingMessage, run, PYTHON_VERSION, SPEC };
