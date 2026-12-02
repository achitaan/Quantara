import type { Json } from "@/lib/client";

export const money = (n: number, currency = "USD") =>
  new Intl.NumberFormat("en-CA", {
    style: "currency",
    currency,
    maximumFractionDigits: 0,
  }).format(n);
export const number = (value: Json | undefined) =>
  typeof value === "number" ? value : 0;
export const text = (value: Json | undefined) =>
  typeof value === "string" ? value : "";
export const label = (s: string) =>
  s.replaceAll("_", " ").replace(/^\w/, (c) => c.toUpperCase());
