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
  applicationName: t.app.name,
  // iPhone'da "Ana Ekrana Ekle" ile tam ekran açılır; durum çubuğu lacivert zeminin üstünde.
  appleWebApp: { capable: true, title: t.app.name, statusBarStyle: "black-translucent" },
  icons: {
    icon: [
      { url: "/icons/icon-48.png", sizes: "48x48" },
      { url: "/icons/icon-192.png", sizes: "192x192" },
    ],
    apple: "/icons/apple-touch-icon.png",
  },
};

export const viewport: Viewport = {
  themeColor: "#050a18",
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
