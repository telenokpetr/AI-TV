import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const windowsPython = path.join(root, ".venv", "Scripts", "python.exe");
const unixPython = path.join(root, ".venv", "bin", "python");
const python = existsSync(windowsPython) ? windowsPython : existsSync(unixPython) ? unixPython : "python";
const env = {
  ...process.env,
  IPTV_ADMIN_USER: process.env.IPTV_ADMIN_USER || "admin",
  IPTV_ADMIN_PASSWORD: process.env.IPTV_ADMIN_PASSWORD || "preview-only",
  IPTV_DATA_DIR: process.env.IPTV_DATA_DIR || path.join(root, "data", "dev"),
  IPTV_MEDIA_DIR: process.env.IPTV_MEDIA_DIR || path.join(root, "samples", "media"),
  IPTV_ENCODER: process.env.IPTV_ENCODER || "software",
  IPTV_TVH_STREAM_URL: process.env.IPTV_TVH_STREAM_URL || "http://127.0.0.1:9981",
};
const child = spawn(python, ["-m", "iptv_manager", ...process.argv.slice(2)], {
  cwd: root,
  env,
  stdio: "inherit",
});
child.on("error", (error) => {
  console.error(`Cannot start Python: ${error.message}`);
  process.exitCode = 1;
});
for (const signal of ["SIGINT", "SIGTERM"]) {
  process.once(signal, () => child.kill(signal));
}
child.on("exit", (code, signal) => {
  process.exitCode = code ?? (signal ? 1 : 0);
});
