#!/usr/bin/env node
// Lays out the npm packages for one release from the PyApp binaries the release job built.
// Usage: node scripts/npm-packages.mjs <version> <binaries-dir> <out-dir>
// Writes <out-dir>/@doctormozg/mozg-eval-<platform> per binary and <out-dir>/mozg-eval last.
import { chmodSync, copyFileSync, existsSync, mkdirSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const SCOPE = "@doctormozg";
const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const REPO = "https://github.com/DoctorMozg/mozg-eval-pipelines";

// Keys are the target triples in the release asset names; values match process.platform/arch.
export const TARGETS = {
  "x86_64-unknown-linux-gnu": { os: "linux", cpu: "x64", libc: "glibc" },
  "aarch64-apple-darwin": { os: "darwin", cpu: "arm64" },
  "x86_64-apple-darwin": { os: "darwin", cpu: "x64" },
  "x86_64-pc-windows-msvc": { os: "win32", cpu: "x64", exe: ".exe" },
};

const common = (version) => ({
  version,
  license: "Apache-2.0",
  homepage: REPO,
  // npm provenance rejects a publish whose repository differs from the workflow's repo.
  repository: { type: "git", url: `git+${REPO}.git` },
});

function writePackage(dir, manifest, readme) {
  mkdirSync(join(dir, "bin"), { recursive: true });
  writeFileSync(join(dir, "package.json"), `${JSON.stringify(manifest, null, 2)}\n`);
  writeFileSync(join(dir, "README.md"), readme);
  for (const file of ["LICENSE", "NOTICE"]) copyFileSync(join(ROOT, file), join(dir, file));
}

export function layOut(version, binaries, out) {
  if (!/^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$/.test(version)) {
    throw new Error(`version must be semver, got ${JSON.stringify(version)}`);
  }
  const platforms = {};
  for (const [target, { os, cpu, libc, exe = "" }] of Object.entries(TARGETS)) {
    const source = join(binaries, `mzeval-${version}-${target}${exe}`);
    if (!existsSync(source)) throw new Error(`missing binary for ${target}: ${source}`);
    const name = `${SCOPE}/mozg-eval-${os}-${cpu}`;
    const dir = join(out, name);
    writePackage(
      dir,
      {
        name,
        ...common(version),
        description: `The mzeval binary for ${os} ${cpu}; install mozg-eval instead.`,
        os: [os],
        cpu: [cpu],
        ...(libc && { libc: [libc] }),
        files: ["bin"],
        // Yarn PnP keeps packages zipped unless told to unpack them, and a zip can't execute.
        preferUnplugged: true,
        publishConfig: { access: "public" },
      },
      `# ${name}\n\nThe \`mzeval\` binary for ${os} ${cpu}. Install [mozg-eval](${REPO}) instead.\n`,
    );
    const binary = join(dir, "bin", `mzeval${exe}`);
    copyFileSync(source, binary);
    // Downloaded workflow artifacts lose the executable bit; npm pack keeps whatever is set.
    chmodSync(binary, 0o755);
    platforms[name] = version;
  }

  const dir = join(out, "mozg-eval");
  writePackage(
    dir,
    {
      name: "mozg-eval",
      ...common(version),
      description: "Vendor-neutral evals for coding-agent plugins and skills",
      keywords: ["evals", "llm", "agents", "claude-code", "codex", "skills"],
      bin: { mzeval: "bin/mzeval.js" },
      files: ["bin"],
      engines: { node: ">=18" },
      optionalDependencies: platforms,
    },
    `# mozg-eval\n\nVendor-neutral evals for coding-agent plugins and skills.\n\n` +
      "```sh\nnpx mozg-eval --help\n```\n\n" +
      `Ships the prebuilt \`mzeval\` binary for Linux x64 (glibc), macOS and Windows x64. ` +
      `Docs: ${REPO}\n`,
  );
  copyFileSync(join(ROOT, "npm", "mzeval.js"), join(dir, "bin", "mzeval.js"));
  chmodSync(join(dir, "bin", "mzeval.js"), 0o755);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const [version, binaries, out] = process.argv.slice(2);
  if (!out) {
    console.error("usage: node scripts/npm-packages.mjs <version> <binaries-dir> <out-dir>");
    process.exit(2);
  }
  layOut(version, resolve(binaries), resolve(out));
  console.log(`laid out mozg-eval ${version} in ${resolve(out)}`);
}
