#!/usr/bin/env node
"use strict";

// Runs the PyApp binary from the platform package npm picked by os, cpu and libc.
const { spawnSync } = require("node:child_process");
const { constants } = require("node:os");

const SCOPE = "@doctormozg";
const PYPI_HINT = "Install the Python package instead: uv tool install mozg-eval";

function fail(message) {
  console.error(`mzeval: ${message}`);
  process.exit(1);
}

function isMusl() {
  // Node reports no glibc version on musl builds; this is how detect-libc checks too.
  return process.platform === "linux" && !process.report.getReport().header.glibcVersionRuntime;
}

function binaryPath() {
  if (process.env.MZEVAL_BINARY) return process.env.MZEVAL_BINARY;
  const pkg = `${SCOPE}/mozg-eval-${process.platform}-${process.arch}`;
  const exe = process.platform === "win32" ? "mzeval.exe" : "mzeval";
  try {
    return require.resolve(`${pkg}/bin/${exe}`);
  } catch {
    if (isMusl()) fail(`musl Linux (Alpine) has no prebuilt binary. ${PYPI_HINT}`);
    fail(
      `${pkg} is not installed. Either ${process.platform} ${process.arch} has no prebuilt ` +
        `binary, or optional dependencies were skipped (--omit=optional, --no-optional). ` +
        PYPI_HINT,
    );
  }
}

const binary = binaryPath();
const result = spawnSync(binary, process.argv.slice(2), { stdio: "inherit" });
if (result.error) fail(`could not start ${binary}: ${result.error.message}`);
process.exitCode = result.signal ? 128 + constants.signals[result.signal] : result.status;
