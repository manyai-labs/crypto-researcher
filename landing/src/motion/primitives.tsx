import React, { useEffect, useId, useRef, useState } from 'react';
import { animate, motion, useReducedMotion, type Variants } from 'framer-motion';
import { ChevronDown } from 'lucide-react';
import {
  DURATION,
  EASE_ENTER,
  STAGGER,
  TRANSITION_ENTER,
  TRAVEL,
  VIEWPORT_ONCE,
} from './tokens';

export interface RevealProps {
  children: React.ReactNode;
  delay?: number;
  y?: number;
  className?: string;
}

export function Reveal({
  children,
  delay = 0,
  y = TRAVEL.md,
  className = '',
}: RevealProps) {
  const reduced = useReducedMotion();
  const clampedY = Math.min(Math.max(y, -TRAVEL.lg), TRAVEL.lg);

  return (
    <motion.div
      initial={{ opacity: 0, y: reduced ? 0 : clampedY }}
      whileInView={{ opacity: 1, y: 0 }}
      viewport={VIEWPORT_ONCE}
      transition={{
        duration: reduced ? DURATION.micro : DURATION.enter,
        delay: reduced ? 0 : delay,
        ease: EASE_ENTER,
      }}
      className={className}
    >
      {children}
    </motion.div>
  );
}

export interface StaggerGroupProps {
  children: React.ReactNode;
  className?: string;
  delayChildren?: number;
}

export function StaggerGroup({
  children,
  className = '',
  delayChildren = 0,
}: StaggerGroupProps) {
  const reduced = useReducedMotion();

  const variants: Variants = {
    hidden: { opacity: 0 },
    visible: {
      opacity: 1,
      transition: {
        staggerChildren: reduced ? 0 : STAGGER,
        delayChildren: reduced ? 0 : delayChildren,
      },
    },
  };

  return (
    <motion.div
      variants={variants}
      initial="hidden"
      whileInView="visible"
      viewport={VIEWPORT_ONCE}
      className={className}
    >
      {children}
    </motion.div>
  );
}

export interface StaggerItemProps {
  children: React.ReactNode;
  className?: string;
  y?: number;
}

export function StaggerItem({
  children,
  className = '',
  y = TRAVEL.sm,
}: StaggerItemProps) {
  const reduced = useReducedMotion();
  const clampedY = Math.min(Math.max(y, -TRAVEL.lg), TRAVEL.lg);

  const itemVariants: Variants = {
    hidden: { opacity: 0, y: reduced ? 0 : clampedY },
    visible: {
      opacity: 1,
      y: 0,
      transition: {
        duration: reduced ? DURATION.micro : DURATION.enter,
        ease: EASE_ENTER,
      },
    },
  };

  return (
    <motion.div variants={itemVariants} className={className}>
      {children}
    </motion.div>
  );
}

export interface PrecisionCardProps extends React.HTMLAttributes<HTMLDivElement> {
  children: React.ReactNode;
  className?: string;
  active?: boolean;
  interactive?: boolean;
}

export function PrecisionCard({
  children,
  className = '',
  active = false,
  interactive = false,
  ...rest
}: PrecisionCardProps) {
  return (
    <div
      {...rest}
      className={[
        'rounded-xl bg-[#0c1018] border transition-colors duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]',
        'shadow-[inset_0_1px_0_0_rgba(255,255,255,0.07)]',
        active
          ? 'border-white/24 bg-[#111622] shadow-[inset_0_1px_0_0_rgba(255,255,255,0.12)]'
          : 'border-white/[0.08]',
        interactive && !active
          ? 'hover:border-white/[0.16] hover:bg-[#101521] cursor-pointer'
          : '',
        className,
      ]
        .filter(Boolean)
        .join(' ')}
    >
      {children}
    </div>
  );
}

export interface AnimatedMetricProps {
  value: number;
  format: (n: number) => string;
  duration?: number;
  className?: string;
}

export function AnimatedMetric({
  value,
  format,
  duration = DURATION.enter,
  className = '',
}: AnimatedMetricProps) {
  const reduced = useReducedMotion();
  const displayRef = useRef<number>(value);
  const [display, setDisplay] = useState<number>(value);

  useEffect(() => {
    const from = displayRef.current;

    if (reduced || from === value || !Number.isFinite(value)) {
      displayRef.current = value;
      setDisplay(value);
      return;
    }

    const controls = animate(from, value, {
      duration,
      ease: EASE_ENTER,
      onUpdate: (latest) => {
        displayRef.current = latest;
        setDisplay(latest);
      },
    });

    return () => {
      controls.stop();
    };
  }, [value, duration, reduced]);

  return (
    <span className={['font-mono tabular-nums', className].filter(Boolean).join(' ')}>
      {format(display)}
    </span>
  );
}

export interface SectionHeaderProps {
  eyebrow: string;
  title: string;
  accent?: string;
  description: string;
  className?: string;
}

export function SectionHeader({
  eyebrow,
  title,
  accent,
  description,
  className = '',
}: SectionHeaderProps) {
  return (
    <Reveal y={TRAVEL.md} className={['max-w-3xl', className].filter(Boolean).join(' ')}>
      <div className="inline-flex items-center gap-2 font-mono text-[11px] font-medium uppercase tracking-[0.12em] text-[#8490a6] mb-3.5">
        <span className="h-px w-5 bg-white/20" aria-hidden="true" />
        <span>{eyebrow}</span>
      </div>
      <h2 className="text-[clamp(1.75rem,3vw,2.5rem)] leading-[1.12] tracking-[-0.025em] font-semibold text-[#eef1f6]">
        {title}
        {accent ? (
          <>
            {' '}
            <span className="font-editorial text-[1.08em] text-[#eef1f6] font-normal">
              {accent}
            </span>
          </>
        ) : null}
      </h2>
      <p className="mt-4 text-[16px] leading-[1.6] text-[#b6c0d2] max-w-[58ch]">
        {description}
      </p>
    </Reveal>
  );
}

export interface ExpandableProofProps {
  label: string;
  badge?: string;
  defaultOpen?: boolean;
  children: React.ReactNode;
  className?: string;
}

export function ExpandableProof({
  label,
  badge,
  defaultOpen = false,
  children,
  className = '',
}: ExpandableProofProps) {
  const [open, setOpen] = useState(defaultOpen);
  const reduced = useReducedMotion();
  const panelId = useId();

  return (
    <div
      className={[
        'overflow-hidden rounded-xl border border-white/[0.08] bg-[#090d15]/90 shadow-[inset_0_1px_0_0_rgba(255,255,255,0.06)]',
        className,
      ]
        .filter(Boolean)
        .join(' ')}
    >
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((prev) => !prev)}
        className="flex w-full items-center justify-between gap-3 px-5 py-3.5 text-left transition-colors duration-200 hover:bg-white/[0.025]"
      >
        <span className="flex flex-wrap items-center gap-2.5">
          <span className="text-[13.5px] font-medium text-[#eef1f6]">
            {label}
          </span>
          {badge ? (
            <span className="rounded-md border border-white/[0.09] bg-white/[0.03] px-2 py-0.5 font-mono text-[10.5px] font-medium text-[#8490a6]">
              {badge}
            </span>
          ) : null}
        </span>

        <span className="inline-flex items-center gap-1.5 font-mono text-[11px] text-[#8490a6]">
          <span className="hidden sm:inline">{open ? 'Hide' : 'Inspect'}</span>
          <ChevronDown
            className={[
              'h-4 w-4 transition-transform duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]',
              open ? 'rotate-180 text-[#eef1f6]' : '',
            ].join(' ')}
            aria-hidden="true"
          />
        </span>
      </button>

      {open ? (
        <motion.div
          id={panelId}
          key="proof-panel"
          initial={{ opacity: 0, y: reduced ? 0 : TRAVEL.sm }}
          animate={{ opacity: 1, y: 0 }}
          transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
          className="border-t border-white/[0.07] px-5 py-5"
        >
          {children}
        </motion.div>
      ) : null}
    </div>
  );
}
