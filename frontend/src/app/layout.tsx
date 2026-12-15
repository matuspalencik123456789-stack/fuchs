import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Kampely",
  description: "AI-assisted advertising operations for agencies",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-zinc-50 text-zinc-900 antialiased dark:bg-zinc-900 dark:text-zinc-100">{children}</body>
    </html>
  );
}
