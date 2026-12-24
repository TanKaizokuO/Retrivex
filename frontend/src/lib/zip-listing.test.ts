// @vitest-environment node
import { strToU8, zipSync } from "fflate";
import { describe, expect, it } from "vitest";

import { extractSelected, listZip } from "@/lib/zip-listing";

const archive = () =>
  new File(
    [
      zipSync({
        "docs/a.txt": strToU8("alpha"),
        "docs/b.txt": strToU8("beta beta"),
        "docs/": new Uint8Array(),
        "__MACOSX/docs/a.txt": strToU8("x"),
        "docs/.hidden": strToU8("x"),
        "inner.zip": strToU8("PK"),
      }) as Uint8Array<ArrayBuffer>,
    ],
    "docs.zip",
  );

describe("listZip", () => {
  it("lists what the server would take, with declared sizes", async () => {
    expect(await listZip(archive())).toEqual({
      entries: [
        { name: "docs/a.txt", size: 5 },
        { name: "docs/b.txt", size: 9 },
      ],
      skipped: 3,
    });
  });

  it("throws for a corrupt archive", async () => {
    await expect(
      listZip(new File(["not a zip at all"], "bad.zip")),
    ).rejects.toThrow();
  });
});

describe("extractSelected", () => {
  it("inflates the named entries, under their base names", async () => {
    const [only, ...rest] = await extractSelected(archive(), ["docs/b.txt"]);
    expect(rest).toEqual([]);
    expect(only.path).toBe("docs/b.txt");
    expect(only.file.name).toBe("b.txt");
    expect(await only.file.text()).toBe("beta beta");
  });

  it("fails for a name that is not there", async () => {
    await expect(extractSelected(archive(), ["nope"])).rejects.toThrow();
  });
});
