/**
 * Locked Motion Language Spec — Calm + Sharp (Premium Forensic Tech)
 * Source of truth: docs/landing-direction-spec.md (§2 & §5.3)
 *
 * Rules:
 * - Single primary UI easing curve (EASE_ENTER) + single exit curve (EASE_EXIT)
 * - Third curve (EASE_AMBIENT = "linear") strictly reserved for >=12s texture loops
 * - All UI durations are exact multiples of BASE_UNIT (0.4s)
 * - ZERO toy springs or overshoot on financial / forensic elements
 */

export const EASE_ENTER = [0.22, 1, 0.36, 1] as const;
export const EASE_EXIT = [0.4, 0, 1, 1] as const;
export const EASE_AMBIENT = 'linear' as const;

export const BASE_UNIT = 0.4;

export const DURATION = {
  micro: 0.2,
  enter: 0.4,
  macro: 0.8,
  ambient: 12.0,
} as const;

export const STAGGER = 0.06;

export const HOLD = {
  beat: 0.3,
  metric: 0.5,
} as const;

export const TRAVEL = {
  sm: 8,
  md: 16,
  lg: 24,
} as const;

export const SCALE_ENTER = 0.96;

export const VIEWPORT_ONCE = {
  once: true,
  amount: 0.16,
} as const;

export const TRANSITION_MICRO = {
  duration: DURATION.micro,
  ease: EASE_ENTER,
} as const;

export const TRANSITION_ENTER = {
  duration: DURATION.enter,
  ease: EASE_ENTER,
} as const;

export const TRANSITION_MACRO = {
  duration: DURATION.macro,
  ease: EASE_ENTER,
} as const;

export const TRANSITION_EXIT = {
  duration: DURATION.micro,
  ease: EASE_EXIT,
} as const;
