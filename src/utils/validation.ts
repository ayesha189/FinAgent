// src/utils/validation.ts
// Shared input checks. The backend repeats the same rules, so these are for fast, friendly feedback only.

// Plain ASCII emails: no emojis, spaces or look-alike characters.
const EMAIL_RE =
  /^[A-Za-z0-9](?:[A-Za-z0-9._%+-]{0,62}[A-Za-z0-9])?@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,}$/;

export function validateEmail(value: string): string | null {
  const v = value.trim();
  if (!v) return 'Please enter your email address.';
  if (v.length > 150 || v.includes('..') || !EMAIL_RE.test(v)) {
    return 'Please enter a valid email address (letters, numbers and . _ % + - only).';
  }
  return null;
}

export function validateName(value: string): string | null {
  const v = value.trim().replace(/\s+/g, ' ');
  if (v.length < 2 || v.length > 100) return 'Name must be between 2 and 100 characters.';
  if (!/^\p{L}[\p{L} .'-]*$/u.test(v)) return "Name can contain only letters, spaces and . ' -";
  return null;
}

export function validatePassword(value: string): string | null {
  if (value.length < 8) return 'Password must contain at least 8 characters.';
  if (new TextEncoder().encode(value).length > 72) return 'Password is too long (72 bytes at most).';
  if (!value.trim()) return 'Password cannot be blank.';
  return null;
}

// Turns a FastAPI error body into one readable sentence.
export function apiErrorMessage(data: any, fallback: string): string {
  const d = data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d) && d.length) {
    return String(d[0]?.msg ?? fallback).replace(/^Value error, /, '');
  }
  return fallback;
}
