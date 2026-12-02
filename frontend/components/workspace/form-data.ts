export const get = (d: FormData, k: string) => String(d.get(k) || "");
export const num = (d: FormData, k: string) => Number(d.get(k));
export const split = (s: string) =>
  s
    .toUpperCase()
    .split(/[\s,]+/)
    .filter(Boolean);
