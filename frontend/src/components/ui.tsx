"use client";

import {
  useEffect,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
} from "react";
import { messages } from "@/i18n";
import { CloseIcon } from "./icons";

const tc = messages().common;

export function TextField({
  label,
  hint,
  ...input
}: InputHTMLAttributes<HTMLInputElement> & { label: string; hint?: string }) {
  return (
    <label className="block text-sm">
      <span className="text-muted">{label}</span>
      <input
        {...input}
        className="mt-1 w-full rounded-xl border border-border bg-bg-0/60 px-4 py-3 text-base outline-none focus:border-accent"
      />
      {hint && <span className="mt-1 block text-xs text-muted">{hint}</span>}
    </label>
  );
}

export function Checkbox({
  checked,
  onChange,
  children,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  children: ReactNode;
}) {
  return (
    <label className="flex cursor-pointer items-start gap-3 text-sm leading-snug">
      <input
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--color-accent)]"
      />
      <span>{children}</span>
    </label>
  );
}

export function PrimaryButton({
  children,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { children: ReactNode }) {
  return (
    <button
      type="button"
      {...props}
      className="w-full btn-primary rounded-xl py-3 font-semibold disabled:opacity-50"
    >
      {children}
    </button>
  );
}

export function SecondaryButton({
  children,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { children: ReactNode }) {
  return (
    <button
      type="button"
      {...props}
      className="w-full py-1 text-sm text-muted underline-offset-4 hover:underline disabled:opacity-50"
    >
      {children}
    </button>
  );
}

export function ErrorText({ children }: { children: ReactNode }) {
  return (
    <p role="alert" className="text-xs text-danger">
      {children}
    </p>
  );
}

export function Heading({ title, body }: { title: string; body?: string }) {
  return (
    <div>
      <h1 className="font-serif text-2xl font-semibold lg:text-3xl">{title}</h1>
      {body && <p className="mt-1 text-sm text-muted">{body}</p>}
    </div>
  );
}

/**
 * Alttan açılan pencere (telefon uygulamalarındaki "sheet"). Arka plana ya da çarpıya
 * basınca, Escape ile de kapanır. Geniş ekranda ortada küçük bir kart olur.
 */
export function Sheet({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title}
      className="fixed inset-0 z-40 flex items-end justify-center bg-black/60 backdrop-blur-sm sm:items-center"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="sheet-in max-h-[88dvh] w-full max-w-[460px] overflow-y-auto rounded-t-[28px] border border-border bg-bg-1 px-5 pb-[max(20px,env(safe-area-inset-bottom))] pt-3 shadow-[var(--shadow)] sm:rounded-[28px]">
        <span className="mx-auto mb-3 block h-1 w-10 rounded-full bg-surface-strong sm:hidden" />
        <div className="mb-3 flex items-center justify-between gap-3">
          <h2 className="font-serif text-xl font-semibold">{title}</h2>
          <button
            type="button"
            onClick={onClose}
            aria-label={tc.close}
            className="rounded-full bg-surface-strong p-1.5 text-muted hover:text-text"
          >
            <CloseIcon size={18} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

/** Altı çizgili yatay sekme satırı; sığmazsa yana kayar. */
export function UnderlineTabs<K extends string>({
  tabs,
  value,
  onChange,
  label,
}: {
  tabs: readonly { key: K; label: string }[];
  value: K;
  onChange: (key: K) => void;
  label: string;
}) {
  return (
    <div
      role="tablist"
      aria-label={label}
      className="no-scrollbar -mx-4 flex gap-5 overflow-x-auto border-b border-border px-4 lg:mx-0 lg:px-0"
    >
      {tabs.map((tab) => {
        const active = tab.key === value;
        return (
          <button
            key={tab.key}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(tab.key)}
            className={`relative shrink-0 whitespace-nowrap pb-2.5 pt-1 text-[15px] transition-colors ${
              active ? "font-semibold text-text" : "text-muted hover:text-text"
            }`}
          >
            {tab.label}
            {active && (
              <span className="btn-primary absolute inset-x-0 -bottom-px h-[3px] rounded-full" />
            )}
          </button>
        );
      })}
    </div>
  );
}

/** Yuvarlak, yarı saydam ikon düğmesi (başlıkların sağındaki arama/ayar gibi). */
export function IconButton({
  label,
  children,
  active = false,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  label: string;
  children: ReactNode;
  active?: boolean;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      {...props}
      className={`flex h-10 w-10 items-center justify-center rounded-full border border-border transition-colors ${
        active ? "bg-accent/15 text-accent" : "bg-surface text-text hover:bg-surface-strong"
      }`}
    >
      {children}
    </button>
  );
}
