import type { Metadata, Viewport } from "next";
import { Caveat, Geist, Playfair_Display } from "next/font/google";
import "./globals.css";
import { messages } from "@/i18n";
import { THEME_BOOT_SCRIPT } from "@/lib/theme";

const geist = Geist({ variable: "--font-geist-sans", subsets: ["latin", "latin-ext"] });
const caveat = Caveat({ variable: "--font-caveat", subsets: ["latin", "latin-ext"] });
const playfair = Playfair_Display({ variable: "--font-playfair", subsets: ["latin", "latin-ext"] });

const t = messages();

export const metadata: Metadata = {
  title: t.app.name,
  description: t.app.tagline,
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: dark)", color: "#0a0e22" },
    { media: "(prefers-color-scheme: light)", color: "#f6f1e9" },
  ],
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="tr"
      className={`${geist.variable} ${caveat.variable} ${playfair.variable}`}
      suppressHydrationWarning
    >
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT_SCRIPT }} />
      </head>
      <body className="min-h-dvh">{children}</body>
    </html>
  );
}
