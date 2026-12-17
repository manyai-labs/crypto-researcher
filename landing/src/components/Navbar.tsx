import { useState } from 'react';
import {
  AnimatePresence,
  motion,
  useMotionValueEvent,
  useReducedMotion,
  useScroll,
} from 'framer-motion';
import { ArrowRight, Menu, X } from 'lucide-react';
import type { ShowcasePayload } from '../data/showcaseData';
import {
  DURATION,
  EASE_EXIT,
  TRANSITION_MICRO,
} from '../motion/tokens';

const NAV_LINKS = [
  { label: 'How It Works', href: '#pipeline' },
  { label: 'Bull vs. Bear', href: '#court' },
  { label: 'Crash Simulator', href: '#risk' },
  { label: 'Smart Alerts', href: '#watchdog' },
  { label: '50 Tokens', href: '#vault' },
] as const;

export function Navbar({
  data,
  isLive,
}: {
  data: ShowcasePayload;
  isLive: boolean;
}) {
  const [scrolled, setScrolled] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const reduced = useReducedMotion();
  const { scrollY, scrollYProgress } = useScroll();

  useMotionValueEvent(scrollY, 'change', (latest) => {
    const next = latest > 24;
    if (next !== scrolled) {
      setScrolled(next);
    }
  });

  const { protocol_count } = data.telemetry;

  return (
    <header
      className={[
        'sticky top-0 z-50 h-[60px] w-full surface-glass transition-colors duration-200',
        scrolled
          ? 'border-b border-white/[0.11] bg-[#06080d]/90'
          : 'border-b border-white/[0.06] bg-[#06080d]/72',
      ].join(' ')}
    >
      <div className="mx-auto flex h-full max-w-7xl items-center justify-between gap-4 px-5 sm:px-6 lg:px-8">
        {/* Brand anchor */}
        <a
          href="#hero"
          className="inline-flex items-center gap-2.5 text-[#eef1f6] focus-visible:rounded-md"
          aria-label="Crux v2 Home"
        >
          <span className="flex h-7 w-7 items-center justify-center rounded-md border border-white/[0.14] bg-[#0c1018] shadow-[inset_0_1px_0_0_rgba(255,255,255,0.09)]">
            <svg
              width="15"
              height="15"
              viewBox="0 0 16 16"
              fill="none"
              aria-hidden="true"
            >
              <path
                d="M8 1.5L14.5 8L8 14.5L1.5 8L8 1.5Z"
                stroke="#eef1f6"
                strokeWidth="1.25"
              />
              <path
                d="M8 4.75V11.25M4.75 8H11.25"
                stroke="#34d399"
                strokeWidth="1.25"
                strokeLinecap="square"
              />
            </svg>
          </span>
          <span className="text-[15px] font-bold tracking-[-0.02em] text-[#eef1f6]">
            CRUX
          </span>
          <span className="rounded border border-white/[0.09] bg-[#0c1018] px-1.5 py-0.5 font-mono text-[10.5px] font-medium text-[#8490a6]">
            v2
          </span>
        </a>

        {/* Friendly human nav links */}
        <nav aria-label="Primary sections" className="hidden lg:flex items-center gap-1">
          {NAV_LINKS.map((item) => (
            <a
              key={item.href}
              href={item.href}
              className="rounded-md px-3 py-1.5 text-[13.5px] font-medium text-[#9aa6bd] transition-colors duration-200 hover:bg-white/[0.04] hover:text-[#eef1f6]"
            >
              {item.label}
            </a>
          ))}
        </nav>

        {/* Right live token pill + primary CTA */}
        <div className="flex items-center gap-2.5">
          <div
            className="hidden xl:inline-flex items-center gap-2 rounded-full border border-white/[0.09] bg-[#0c1018]/90 px-3 py-1 text-[12px] font-medium tabular-nums text-[#b6c0d2]"
            title={isLive ? 'Connected to live local vault' : 'Verified vault snapshot'}
          >
            <span
              className="h-1.5 w-1.5 rounded-full bg-emerald-400"
              aria-hidden="true"
            />
            <span>{protocol_count} Live Tokens</span>
          </div>

          <a
            href="/app"
            className="btn-primary-luminous inline-flex h-9 items-center gap-1.5 rounded-lg px-3.5 text-[13px]"
          >
            <span>Open Crux App</span>
            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </a>

          <button
            type="button"
            onClick={() => setMobileOpen((prev) => !prev)}
            aria-expanded={mobileOpen}
            aria-controls="mobile-nav-drawer"
            aria-label={mobileOpen ? 'Close navigation menu' : 'Open navigation menu'}
            className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-white/[0.10] bg-[#0c1018] text-[#b6c0d2] transition-colors duration-200 hover:border-white/[0.18] hover:text-[#eef1f6] lg:hidden"
          >
            {mobileOpen ? (
              <X className="h-4 w-4" aria-hidden="true" />
            ) : (
              <Menu className="h-4 w-4" aria-hidden="true" />
            )}
          </button>
        </div>
      </div>

      {/* Tier 3 Texture: hairline scroll progress indicator (disabled under reduced motion) */}
      {!reduced ? (
        <motion.div
          aria-hidden="true"
          style={{ scaleX: scrollYProgress, transformOrigin: '0% 50%' }}
          className="pointer-events-none absolute bottom-0 left-0 right-0 h-[2px] bg-emerald-400/75"
        />
      ) : null}

      {/* Mobile navigation drawer */}
      <AnimatePresence>
        {mobileOpen ? (
          <motion.div
            id="mobile-nav-drawer"
            initial={{ opacity: 0, y: reduced ? 0 : -8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{
              opacity: 0,
              y: reduced ? 0 : -8,
              transition: { duration: DURATION.micro, ease: EASE_EXIT },
            }}
            transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
            className="border-b border-white/[0.10] bg-[#080b12]/95 px-5 py-4 backdrop-blur-md lg:hidden"
          >
            <nav aria-label="Mobile sections" className="grid grid-cols-2 gap-2">
              {NAV_LINKS.map((item) => (
                <a
                  key={item.href}
                  href={item.href}
                  onClick={() => setMobileOpen(false)}
                  className="rounded-lg border border-white/[0.07] bg-[#0c1018] px-3 py-2.5 text-[13px] font-medium text-[#b6c0d2] transition-colors duration-200 hover:border-white/[0.15] hover:text-[#eef1f6]"
                >
                  {item.label}
                </a>
              ))}
            </nav>
            <div className="mt-3 flex items-center justify-between rounded-lg border border-white/[0.08] bg-[#0c1018] px-3 py-2 text-[12px] text-[#8490a6]">
              <span className="inline-flex items-center gap-2 text-[#b6c0d2]">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" aria-hidden="true" />
                {protocol_count} Live Tokens Monitored
              </span>
              <span className="font-mono text-[10.5px] text-emerald-400">
                {isLive ? 'LIVE' : 'VERIFIED'}
              </span>
            </div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </header>
  );
}
