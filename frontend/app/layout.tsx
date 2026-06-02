import type { Metadata, Viewport } from "next";
import { GeistSans } from "geist/font/sans";
import { GeistMono } from "geist/font/mono";
import "./globals.css";

export const metadata: Metadata = {
  title: "Kosovo Legal AI — Legal Research System",
  description:
    "Enterprise AI-powered legal research over the complete Kosovo Official Gazette corpus. " +
    "Multi-agent pipeline with hybrid semantic + keyword search.",
  keywords:  ["Kosovo law", "legal AI", "Gazeta Zyrtare", "legal research"],
  authors:   [{ name: "Kosovo Legal AI" }],
  robots:    "noindex, nofollow",   // Enterprise internal tool
};

export const viewport: Viewport = {
  themeColor:    "#09090b",
  colorScheme:   "dark",
  width:         "device-width",
  initialScale:  1,
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html
      lang="sq"
      className={`${GeistSans.variable} ${GeistMono.variable} dark`}
      suppressHydrationWarning
    >
      <body className="antialiased overflow-hidden bg-[#09090b]">
        {children}
      </body>
    </html>
  );
}
