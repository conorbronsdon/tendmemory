#!/usr/bin/env node
// Thin launcher for the tendmemory Python package.
//
// It contains no tendmemory logic. It finds uvx, then pipx, and runs the
// published Python package at the version pinned in package.json:
//
//   uvx --from tendmemory==<version> tendmem <args>
//   pipx run --spec tendmemory==<version> tendmem <args>
//
// Arguments, stdin, stdout, stderr and the exit code pass through unchanged.
// It never installs anything.
'use strict';

const childProcess = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const pkg = require('../package.json');

const PYTHON_VERSION = pkg.tendmemory.pythonVersion;
const SPEC = `tendmemory==${PYTHON_VERSION}`;

// Exit code when neither runner is found, as a shell does for "command not found".
const EXIT_NOT_FOUND = 127;

const RUNNERS = [
  { name: 'uvx', args: (rest) => ['--from', SPEC, 'tendmem', ...rest] },
  { name: 'pipx', args: (rest) => ['run', '--spec', SPEC, 'tendmem', ...rest] },
];

function pathEntries(env) {
  // Windows keeps the variable as "Path"; look it up without regard to case there.
  let value;
  if (process.platform === 'win32') {
    const key = Object.keys(env).find((k) => k.toUpperCase() === 'PATH');
    value = key === undefined ? '' : env[key];
  } else {
    value = env.PATH || '';
  }
  // An empty entry means the current directory on POSIX. Skip it, so a file
  // in the working directory is never picked up by accident.
  return value.split(path.delimiter).filter((dir) => dir !== '');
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

// Returns { found: path } or { found: null, scriptsOnly: [paths] }.
//
// On Windows only .exe and .com files are used. A .cmd or .bat file would
// have to run through cmd.exe, which re-parses the arguments (%VAR%, ^, &, "),
// so arguments could not pass through unchanged. Such files are reported, not run.
function findOnPath(name, env) {
  const scriptsOnly = [];
  for (const dir of pathEntries(env)) {
    if (process.platform === 'win32') {
      for (const ext of ['.exe', '.com']) {
        const candidate = path.join(dir, name + ext);
        if (isFile(candidate)) return { found: candidate };
      }
      for (const ext of ['.cmd', '.bat']) {
        const candidate = path.join(dir, name + ext);
        if (isFile(candidate)) scriptsOnly.push(candidate);
      }
    } else {
      const candidate = path.join(dir, name);
      if (isExecutable(candidate)) return { found: candidate };
    }
  }
  return { found: null, scriptsOnly };
}

function missingMessage(skipped) {
  const lines = [
    'tendmem: neither uvx nor pipx was found on PATH.',
    '',
    `This npm package is a launcher. It runs the Python package ${SPEC}`,
    'through uvx or pipx, and it does not install either one for you.',
    '',
    'Install one of them, then run the command again:',
    '  uv (provides uvx): https://docs.astral.sh/uv/getting-started/installation/',
    '  pipx:              https://pipx.pypa.io/stable/installation/',
    '',
    `Or install the Python package directly: pipx install "${SPEC}"`,
  ];
  if (skipped.length > 0) {
    lines.push(
      '',
      'These were found but not used, because a .cmd or .bat file cannot',
      'receive arguments unchanged:',
      ...skipped.map((p) => `  ${p}`),
    );
  }
  return lines.join('\n') + '\n';
}

function run(argv, env) {
  const skipped = [];
  for (const runner of RUNNERS) {
    const result = findOnPath(runner.name, env);
    if (result.found) {
      return launch(result.found, runner.args(argv), env);
    }
    skipped.push(...result.scriptsOnly);
  }
  process.stderr.write(missingMessage(skipped));
  process.exitCode = EXIT_NOT_FOUND;
  return null;
}

function launch(file, args, env) {
  // There is no shell here. Node quotes each argument for the target, so spaces, quotes and
  // empty strings reach tendmem as separate, unchanged arguments.
  const child = childProcess.spawn(file, args, { stdio: 'inherit', env });

  const forwarded = process.platform === 'win32'
    ? ['SIGINT', 'SIGBREAK']
    : ['SIGINT', 'SIGTERM', 'SIGHUP', 'SIGQUIT', 'SIGUSR1', 'SIGUSR2'];
  const handlers = new Map();
  for (const sig of forwarded) {
    const handler = () => {
      // On Windows, Ctrl+C and Ctrl+Break already reach every process on the
      // console, and child.kill() would terminate the child outright. So the
      // launcher only stays alive to report the child's exit code.
      if (process.platform !== 'win32') {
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
      process.exit(128 + num);
    }
    process.exit(code === null ? 1 : code);
  });
  return child;
}

if (require.main === module) {
  run(process.argv.slice(2), process.env);
}

module.exports = { findOnPath, missingMessage, run, PYTHON_VERSION, SPEC };
