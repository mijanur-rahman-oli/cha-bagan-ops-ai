// Runs the Next.js CLI with settings from frontend/.env.local only (loaded by `node --env-file=.env.local`).
// PORT is required (a missing value stops the command). NEXT_PUBLIC_API_URL is optional: src/lib/api.ts falls back
// to http://127.0.0.1:8001, so switching to the nginx load balancer (:8080) is a one-line .env.local edit.
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import path from "node:path";

const REQUIRED = {
  dev: ["PORT"],
  start: ["PORT"],
  build: [],
};

const command = process.argv[2];
if (!(command in REQUIRED)) {
  console.error(`usage: node scripts/next.mjs <${Object.keys(REQUIRED).join("|")}>`);
  process.exit(2);
}

const missing = REQUIRED[command].filter((name) => !process.env[name]?.trim());
if (missing.length) {
  console.error(`${missing.join(", ")} not set in frontend/.env.local (copy frontend/.env.example)`);
  process.exit(1);
}

const port = process.env.PORT?.trim();
if (command !== "build" && !/^\d+$/.test(port)) {
  console.error(`PORT=${JSON.stringify(port)} must be an integer`);
  process.exit(1);
}

const require = createRequire(import.meta.url);
const pkgPath = require.resolve("next/package.json");
const { bin } = require(pkgPath);
const nextBin = path.join(path.dirname(pkgPath), typeof bin === "string" ? bin : bin.next);

const args = [nextBin, command, ...(command === "build" ? [] : ["-p", port]), ...process.argv.slice(3)];
const child = spawn(process.execPath, args, { stdio: "inherit", env: process.env });
child.on("exit", (code, signal) => process.exit(signal ? 1 : (code ?? 1)));
