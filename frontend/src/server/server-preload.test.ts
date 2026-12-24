// @vitest-environment node
import { spawn, type ChildProcess } from "node:child_process";
import { readFileSync } from "node:fs";
import net from "node:net";
import { afterEach, describe, expect, it } from "vitest";

/** What the shipped `start` script loads into Node before Next. */
const { scripts } = JSON.parse(readFileSync("package.json", "utf8")) as {
  scripts: { start: string };
};
const NODE_ARGS = /^node (.*?) ?node_modules\/next\/dist\/bin\/next start$/
  .exec(scripts.start)?.[1]
  ?.split(" ");

/** A plain server, checking its limits often enough to test with short ones. */
const SERVER = `
const http = require("node:http");
const server = http.createServer({ connectionsCheckingInterval: 50 }, (request, response) => {
  request.resume();
  request.on("end", () => response.end("ok"));
});
server.listen(0, "127.0.0.1", () => {
  const { requestTimeout, headersTimeout } = server;
  console.log(JSON.stringify({ port: server.address().port, requestTimeout, headersTimeout }));
});
`;

interface Started {
  port: number;
  requestTimeout: number;
  headersTimeout: number;
}

let child: ChildProcess | undefined;

afterEach(() => {
  child?.kill();
});

function start(seconds?: string): Promise<Started> {
  const env = { ...process.env };
  delete env.RETRIVEX_WEB_REQUEST_TIMEOUT_SECONDS;
  if (seconds !== undefined) env.RETRIVEX_WEB_REQUEST_TIMEOUT_SECONDS = seconds;
  const started = spawn(process.execPath, [...(NODE_ARGS ?? []), "-e", SERVER], {
    env,
    stdio: ["ignore", "pipe", "inherit"],
  });
  child = started;
  return new Promise((resolve, reject) => {
    started.once("error", reject);
    started.once("exit", (code) => reject(new Error(`exited with ${code}`)));
    started.stdout.once("data", (line: Buffer) =>
      resolve(JSON.parse(line.toString()) as Started),
    );
  });
}

/** Sends half a request, the rest after `pause` ms, and gives the status line. */
function upload(port: number, pause: number): Promise<string> {
  return new Promise((resolve, reject) => {
    let rest: ReturnType<typeof setTimeout>;
    const socket = net.connect(port, "127.0.0.1", () => {
      socket.write(
        "POST / HTTP/1.1\r\nHost: x\r\nConnection: close\r\nContent-Length: 2\r\n\r\na",
      );
      rest = setTimeout(() => socket.write("b"), pause);
    });
    let answer = "";
    socket.on("data", (chunk) => (answer += chunk.toString()));
    socket.on("error", reject);
    socket.on("close", () => {
      clearTimeout(rest);
      resolve(answer.split("\r\n")[0]!);
    });
  });
}

describe("the start command", () => {
  it("loads something into Node before Next", () => {
    expect(NODE_ARGS).toBeDefined();
  });

  it("allows an hour for a whole request and keeps the header limit", async () => {
    expect(await start()).toMatchObject({
      requestTimeout: 3_600_000,
      headersTimeout: 60_000,
    });
  });

  it.each(["", "0", "-5", "soon", "Infinity"])(
    "never lifts the limit for the setting %j",
    async (value) => {
      expect((await start(value)).requestTimeout).toBe(3_600_000);
    },
  );

  it("cuts a request that is slower than a short limit", async () => {
    const { port, headersTimeout } = await start("0.3");
    // Node would swap a longer header limit with the request limit.
    expect(headersTimeout).toBe(300);
    expect(await upload(port, 3000)).toBe("HTTP/1.1 408 Request Timeout");
  });

  it("does not cut the same request under a longer limit", async () => {
    const { port } = await start("20");
    expect(await upload(port, 800)).toBe("HTTP/1.1 200 OK");
  });
});
