/**
 * The marmot as a small, still portrait: the author of feed entries, the face
 * on empty and loading states. It is a plain image, so any number of these
 * can sit on a page; only the sidebar and the Today stage use the live 3D
 * marmot.
 */
export function MarmotAvatar({
  size = "md",
  working = false,
}: {
  size?: "sm" | "md" | "lg";
  /** Adds a slow bob while the marmot is busy (not under reduced motion). */
  working?: boolean;
}) {
  return (
    <span
      className={"marmot-avatar " + size + (working ? " is-working" : "")}
      aria-hidden="true"
    >
      <img src="/marmot/portrait.webp" alt="" width="64" height="64" />
    </span>
  );
}

/** The full portrait, used on empty states and the sign-in screen. */
export function MarmotPortrait({ className = "" }: { className?: string }) {
  return (
    <img
      className={"marmot-portrait " + className}
      src="/marmot/portrait.webp"
      alt=""
      width="180"
      height="180"
    />
  );
}
