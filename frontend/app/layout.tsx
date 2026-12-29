import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "MJ Instagram AutoPoster",
  description: "A private daily publishing workspace for Instagram Business.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}