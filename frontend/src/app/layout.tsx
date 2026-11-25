import type { Metadata, Viewport } from "next";
import { Fraunces, Geist } from "next/font/google";
import "./globals.css";
import { messages } from "@/i18n";
import { THEME_BOOT_SCRIPT } from "@/lib/theme";

const geist = Geist({ variable: "--font-geist-sans", subsets: ["latin", "latin-ext"] });
// Başlıklar: Fraunces (yumuşak, karakterli bir serif). Metin: Geist.
const display = Fraunces({ variable: "--font-display", subsets: ["latin", "latin-ext"] });

const t = messages();

export const metadata: Metadata = {
  title: t.app.name,
  description: t.app.tagline,
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: dark)", color: "#0c090b" },
    { media: "(prefers-color-scheme: light)", color: "#f7f1ea" },
  ],
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="tr" className={`${geist.variable} ${display.variable}`} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT_SCRIPT }} />
      </head>
      <body className="min-h-dvh">{children}</body>
    </html>
  );
}
