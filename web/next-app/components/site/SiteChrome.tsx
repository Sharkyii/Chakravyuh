"use client";

import { useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ArrowUpRight, Github, Linkedin, Shield } from "lucide-react";

export const REPO_URL = "https://github.com/Sharkyii/Chakravyuh";

export const team = [
  {
    name: "Sneh Kansagara",
    role: "Co-builder",
    photo: "/team/sneh-kansagara.png",
    initials: "SK",
    linkedin: "https://www.linkedin.com/in/sneh-kansagara-b61362312/",
    github: "https://github.com/Sharkyii",
  },
  {
    name: "Priyanshu Jha",
    role: "Co-builder",
    photo: "/team/priyanshu-jha.jpeg",
    initials: "PJ",
    linkedin: "https://www.linkedin.com/in/priyanshu-jha-b74129324/",
    github: "https://github.com/priyanshuiiitm",
  },
];

/** Shows a team photo, or an initials mark if the image fails to load. */
function TeamAvatar({ member }: { member: (typeof team)[number] }) {
  const [imageAvailable, setImageAvailable] = useState(true);
  if (!member.photo || !imageAvailable) {
    return (
      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full border border-white/10 bg-white/5 text-xs font-semibold text-orange-200">
        {member.initials}
      </div>
    );
  }
  return (
    <div className="h-10 w-10 shrink-0 overflow-hidden rounded-full border border-white/10">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={member.photo} alt={`${member.name} profile`} className="h-full w-full object-cover" onError={() => setImageAvailable(false)} />
    </div>
  );
}

export function Logo() {
  return (
    <Link href="/" className="group flex items-center gap-2.5" aria-label="Chakravyuh home">
      <span className="gradient-border flex h-8 w-8 items-center justify-center rounded-lg bg-white/[0.03]">
        <Shield className="h-4 w-4 text-orange-400" />
      </span>
      <span className="text-sm font-semibold tracking-[0.12em] text-white">CHAKRAVYUH</span>
    </Link>
  );
}

const navLinks = [
  { href: "/dashboard", label: "Dashboard" },
  { href: "/analyst-feedback", label: "Feedback loop" },
  { href: "/deployment", label: "Deployment" },
];

export function SiteNav() {
  const pathname = usePathname() ?? "/";
  return (
    <header className="sticky top-0 z-40 border-b border-white/[0.06] bg-[#0A0A0B]/70 backdrop-blur-xl">
      <div className="mx-auto flex h-16 max-w-6xl items-center justify-between px-5">
        <Logo />
        <nav className="flex items-center gap-1 text-sm">
          {navLinks.map(link => {
            const active = pathname.startsWith(link.href);
            return (
              <Link
                key={link.href}
                href={link.href}
                className={`hidden rounded-lg px-3 py-1.5 transition-colors sm:block ${
                  active ? "bg-white/[0.06] text-white" : "text-zinc-400 hover:text-white"
                }`}
              >
                {link.label}
              </Link>
            );
          })}
          <a
            href={REPO_URL}
            target="_blank"
            rel="noreferrer"
            className="ml-1 flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-zinc-300 transition-colors hover:border-white/20 hover:text-white"
          >
            <Github className="h-4 w-4" />
            <span className="hidden md:inline">GitHub</span>
          </a>
        </nav>
      </div>
    </header>
  );
}

export function SiteFooter() {
  return (
    <footer className="relative z-10 border-t border-white/[0.06]">
      <div className="mx-auto flex max-w-6xl flex-col gap-8 px-5 py-10 md:flex-row md:items-center md:justify-between">
        <div className="max-w-sm">
          <Logo />
          <p className="mt-3 text-sm leading-relaxed text-zinc-500">
            GenAI payment-fraud simulation and explainable, pre-authorisation detection. Built for the Mastercard
            Innovation Challenge 2026.
          </p>
        </div>
        <div className="flex flex-wrap gap-6">
          {team.map(member => (
            <div key={member.name} className="flex items-center gap-3">
              <TeamAvatar member={member} />
              <div>
                <p className="text-sm font-medium text-white">{member.name}</p>
                <div className="mt-1 flex items-center gap-2 text-zinc-500">
                  <a href={member.linkedin} target="_blank" rel="noreferrer" aria-label={`${member.name} on LinkedIn`} className="hover:text-white">
                    <Linkedin className="h-3.5 w-3.5" />
                  </a>
                  <a href={member.github} target="_blank" rel="noreferrer" aria-label={`${member.name} on GitHub`} className="hover:text-white">
                    <Github className="h-3.5 w-3.5" />
                  </a>
                  <span className="text-xs">{member.role}</span>
                </div>
              </div>
            </div>
          ))}
        </div>
      </div>
    </footer>
  );
}

export function PageShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="relative min-h-screen bg-[#0A0A0B]">
      <div className="ai-aurora" aria-hidden />
      <SiteNav />
      <div className="relative z-10">{children}</div>
      <SiteFooter />
    </div>
  );
}

/** Small external-link arrow used inside buttons. */
export function OutArrow() {
  return <ArrowUpRight className="h-4 w-4 transition-transform group-hover:-translate-y-0.5 group-hover:translate-x-0.5" />;
}
