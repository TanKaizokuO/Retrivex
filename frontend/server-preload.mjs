/**
 * Loaded into Node before the web server: `node --import ./server-preload.mjs ...`, as `start` in
 * package.json does. A standalone build needs the same flag before its `server.js`.
 *
 * Node gives a client 300 s to send a whole request, and `next start` has no setting for it, so a
 * slower upload was cut with a bare 408. This allows an hour: a 500 MB batch needs about 35
 * minutes at 2 Mbit/s. The limit on request headers stays at Node's 60 s. It is never lifted
 * altogether, and it does not touch response bodies, so event streams stay open.
 *
 * `RETRIVEX_WEB_REQUEST_TIMEOUT_SECONDS` changes it. It is read from the process environment:
 * Next's `.env` files may not be loaded yet when the server starts to listen.
 */
import net from "node:net";

const DEFAULT_SECONDS = 3600;
const setting = Number(process.env.RETRIVEX_WEB_REQUEST_TIMEOUT_SECONDS);
const seconds =
  Number.isFinite(setting) && setting > 0 ? setting : DEFAULT_SECONDS;
const limit = Math.ceil(seconds * 1000);

// Next creates the server itself, so the limits are set where every server starts.
const { listen } = net.Server.prototype;
net.Server.prototype.listen = function (...args) {
  // Only HTTP and HTTPS servers have these.
  if (typeof this.requestTimeout === "number") {
    this.requestTimeout = limit;
    // Node swaps the two limits when the one for headers is the longer.
    this.headersTimeout = Math.min(this.headersTimeout, limit);
  }
  return listen.apply(this, args);
};
