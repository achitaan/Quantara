/**
 * The marmot as a small, still portrait: the author of the marmot's messages, the face
 * on empty and loading states. It is a plain image, so any number of these
 * can sit on a page; only the sidebar and the Today greeting use the live 3D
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
