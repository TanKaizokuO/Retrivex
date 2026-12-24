import type { Metadata } from "next";

import { NotFoundState } from "@/components/states";

export const metadata: Metadata = { title: "Page not found" };

export default function NotFound() {
  return (
    <div className="page pt-8">
      <NotFoundState what="Page" href="/" linkLabel="Go to the home page" />
    </div>
  );
}
