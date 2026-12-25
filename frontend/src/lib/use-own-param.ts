"use client";

import { useParams } from "next/navigation";
import { useState } from "react";

/**
 * A route parameter of this page. A page that was left stays mounted, hidden, and `useParams`
 * then gives it the open page's parameters, so the value it was mounted with is kept. Next keeps
 * one instance of a page per value of its parameter.
 */
export function useOwnParam(name: string): string {
  const params = useParams<Record<string, string>>();
  const [own] = useState(params[name]);
  return own;
}
