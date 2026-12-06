// Run with: node --test tests/npm/*.test.mjs
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import {
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { after, before, describe, test } from "node:test";
import { fileURLToPath } from "node:url";

import { layOut, TARGETS } from "../../scripts/npm-packages.mjs";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const LAUNCHER = join(ROOT, "npm", "mzeval.js");
const unix = { skip: process.platform === "win32" && "fake binaries are shell scripts" };

function script(path, body) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, `#!/bin/sh\n${body}\n`, { mode: 0o755 });
  return path;
}

function launch(launcher, args, env = {}) {
  const { MZEVAL_BINARY: _, ...base } = process.env;
  return spawnSync(process.execPath, [launcher, ...args], {
    encoding: "utf8",
    env: { ...base, ...env },
  });
}

describe("launcher", unix, () => {
  let work;
  before(() => {
    work = mkdtempSync(join(tmpdir(), "mzeval-npm-"));
  });
  after(() => rmSync(work, { recursive: true, force: true }));

  test("passes arguments, output and exit code through", () => {
    const fake = script(join(work, "fake"), 'echo "args:$*"; exit 3');
    const result = launch(LAUNCHER, ["run", "a b"], { MZEVAL_BINARY: fake });
    assert.equal(result.status, 3);
    assert.equal(result.stdout, "args:run a b\n");
  });

  test("reports a signal the binary died from as 128 + its number", () => {
    const fake = script(join(work, "killed"), "kill -TERM $$");
    assert.equal(launch(LAUNCHER, [], { MZEVAL_BINARY: fake }).status, 143);
  });

  test("names the binary it could not start", () => {
    const result = launch(LAUNCHER, [], { MZEVAL_BINARY: join(work, "absent") });
    assert.equal(result.status, 1);
    assert.match(result.stderr, /could not start .*absent/);
  });

  test("finds the binary in the installed platform package", () => {
    const modules = join(work, "project", "node_modules");
    const launcher = join(modules, "mozg-eval", "bin", "mzeval.js");
    mkdirSync(dirname(launcher), { recursive: true });
    copyFileSync(LAUNCHER, launcher);
    const pkg = join(modules, "@doctormozg", `mozg-eval-${process.platform}-${process.arch}`);
    script(join(pkg, "bin", "mzeval"), "echo from-package");
    assert.equal(launch(launcher, []).stdout, "from-package\n");
  });

  test("explains a missing platform package", () => {
    const launcher = join(work, "bare", "node_modules", "mozg-eval", "bin", "mzeval.js");
    mkdirSync(dirname(launcher), { recursive: true });
    copyFileSync(LAUNCHER, launcher);
    const result = launch(launcher, []);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /uv tool install mozg-eval/);
  });
});

describe("package layout", () => {
  const version = "1.2.3";
  let binaries;
  let out;
  before(() => {
    binaries = mkdtempSync(join(tmpdir(), "mzeval-bin-"));
    out = mkdtempSync(join(tmpdir(), "mzeval-out-"));
    for (const [target, { exe = "" }] of Object.entries(TARGETS)) {
      writeFileSync(join(binaries, `mzeval-${version}-${target}${exe}`), target, { mode: 0o644 });
    }
    layOut(version, binaries, out);
  });
  after(() => {
    rmSync(binaries, { recursive: true, force: true });
    rmSync(out, { recursive: true, force: true });
  });

  const manifest = (name) => JSON.parse(readFileSync(join(out, name, "package.json"), "utf8"));

  test("the root package depends on every platform package at the same version", () => {
    const root = manifest("mozg-eval");
    assert.deepEqual(root.optionalDependencies, {
      "@doctormozg/mozg-eval-linux-x64": version,
      "@doctormozg/mozg-eval-darwin-arm64": version,
      "@doctormozg/mozg-eval-darwin-x64": version,
      "@doctormozg/mozg-eval-win32-x64": version,
    });
    assert.deepEqual(root.bin, { mzeval: "bin/mzeval.js" });
    assert.equal(readFileSync(join(out, "mozg-eval", "bin", "mzeval.js"), "utf8"),
      readFileSync(LAUNCHER, "utf8"));
  });

  test("platform packages restrict install to their os, cpu and libc", () => {
    const linux = manifest("@doctormozg/mozg-eval-linux-x64");
    assert.deepEqual([linux.os, linux.cpu, linux.libc], [["linux"], ["x64"], ["glibc"]]);
    assert.equal(linux.publishConfig.access, "public");
    assert.equal(linux.preferUnplugged, true);
    assert.equal(manifest("@doctormozg/mozg-eval-darwin-arm64").libc, undefined);
  });

  test("binaries are copied executable under the name the launcher resolves", unix, () => {
    const linux = join(out, "@doctormozg/mozg-eval-linux-x64", "bin", "mzeval");
    assert.equal(readFileSync(linux, "utf8"), "x86_64-unknown-linux-gnu");
    assert.equal(statSync(linux).mode & 0o111, 0o111);
    const windows = join(out, "@doctormozg/mozg-eval-win32-x64", "bin", "mzeval.exe");
    assert.equal(readFileSync(windows, "utf8"), "x86_64-pc-windows-msvc");
  });

  test("every package carries the repository npm provenance checks", () => {
    for (const name of ["mozg-eval", "@doctormozg/mozg-eval-win32-x64"]) {
      assert.equal(manifest(name).repository.url,
        "git+https://github.com/DoctorMozg/mozg-eval-pipelines.git");
    }
  });

  test("a missing binary names its target", () => {
    const partial = mkdtempSync(join(tmpdir(), "mzeval-partial-"));
    try {
      assert.throws(() => layOut(version, partial, join(partial, "out")),
        /missing binary for x86_64-unknown-linux-gnu/);
    } finally {
      rmSync(partial, { recursive: true, force: true });
    }
  });

  test("a version that is not semver is rejected", () => {
    assert.throws(() => layOut("v1.2.3", binaries, out), /version must be semver/);
  });
});
