// Run a TypeScript script that imports packages Node cannot load by itself
// (material-color-utilities ships ESM without file extensions), through Vite.
import { createServer } from "vite";

const file = process.argv[2];
if (!file) throw new Error("usage: node scripts/run.mjs <script.ts>");
const server = await createServer({
  logLevel: "error",
  appType: "custom",
  server: { middlewareMode: true },
  ssr: { noExternal: ["@material/material-color-utilities"] },
});
try {
  await server.ssrLoadModule(file);
} finally {
  await server.close();
}
