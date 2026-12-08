// Independent experimental static website. Never touches the formal 4175 host.
import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { resolve, sep } from "node:path";
const root = resolve(new URL("../apps/mobile/dist-recapture", import.meta.url).pathname);
const server = createServer(async (request, response) => {
  try {
    const pathname = decodeURIComponent(new URL(request.url, "http://localhost").pathname);
    const path = resolve(root, "." + (pathname === "/" ? "/index.html" : pathname));
    if (!path.startsWith(root + sep)) { response.writeHead(404); response.end(); return; }
    const bytes = await readFile(path);
    const type = path.endsWith(".js") ? "text/javascript" : path.endsWith(".css") ? "text/css" : path.endsWith(".html") ? "text/html" : "application/octet-stream";
    response.writeHead(200, { "Content-Type": type, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" });
    response.end(bytes);
  } catch { response.writeHead(404); response.end(); }
});
server.listen(Number(process.env.PORT || 4176), "127.0.0.1");
