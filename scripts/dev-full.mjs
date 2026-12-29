import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, "..");

const apiProc = spawn(
  path.join(rootDir, ".venv", "bin", "uvicorn"),
  ["services.api.app.main:app", "--reload", "--host", "127.0.0.1", "--port", "8000"],
  { cwd: rootDir, stdio: "inherit" }
);

const webProc = spawn("pnpm", ["--filter", "@musix/web", "dev"], {
  cwd: rootDir,
  stdio: "inherit",
});

function shutdown(signal) {
  apiProc.kill(signal);
  webProc.kill(signal);
  process.exit(0);
}

process.on("SIGINT", () => shutdown("SIGINT"));
process.on("SIGTERM", () => shutdown("SIGTERM"));
