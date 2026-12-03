import type { Metadata } from "next";
import "./globals.css";
import "./field.css";
import "./shell.css";
import "./today.css";
import "./surfaces.css";
import "./phase2.css";
export const metadata: Metadata = {
  title: "Quantara · Research workspace",
  description: "Local-first portfolio research and strategy simulation",
  icons: { icon: "/marmot/portrait.webp" },
};
export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" data-theme="light" suppressHydrationWarning>
      <body>
        <script
          dangerouslySetInnerHTML={{
            __html: `try{var t=localStorage.getItem("quantara-theme");if(t==="dark"||t==="light")document.documentElement.dataset.theme=t}catch(e){}`,
          }}
        />
        {children}
      </body>
    </html>
  );
}
