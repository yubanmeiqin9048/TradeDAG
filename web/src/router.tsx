import { useSyncExternalStore, type MouseEvent, type ReactNode } from "react";

function subscribe(callback: () => void): () => void {
  window.addEventListener("popstate", callback);
  window.addEventListener("route-change", callback);
  return () => {
    window.removeEventListener("popstate", callback);
    window.removeEventListener("route-change", callback);
  };
}

function snapshot(): string {
  return `${window.location.pathname}${window.location.search}`;
}

export function useLocation(): string {
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}

export function navigate(href: string, options: { replace?: boolean } = {}): void {
  const current = snapshot();
  if (current === href) return;
  if (options.replace) {
    window.history.replaceState({}, "", href);
  } else {
    window.history.pushState({}, "", href);
  }
  window.dispatchEvent(new Event("route-change"));
}

export function withQuery(path: string, values: Record<string, string | null | undefined>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value !== null && value !== undefined && value !== "") params.set(key, value);
  }
  const query = params.toString();
  return query ? `${path}?${query}` : path;
}

export function queryValue(location: string, key: string): string | null {
  const query = location.split("?")[1] ?? "";
  return new URLSearchParams(query).get(key);
}

export function Link({
  href,
  children,
  className,
  ariaCurrent,
  onClick,
  onNavigate,
}: {
  href: string;
  children: ReactNode;
  className?: string;
  ariaCurrent?: "page" | undefined;
  onClick?: (event: MouseEvent<HTMLAnchorElement>) => void;
  onNavigate?: () => boolean;
}) {
  function follow(event: MouseEvent<HTMLAnchorElement>) {
    onClick?.(event);
    if (event.defaultPrevented) return;
    if (
      event.button !== 0 ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.altKey ||
      event.currentTarget.target
    ) {
      return;
    }
    if (event.currentTarget.origin !== window.location.origin) return;
    if (onNavigate && !onNavigate()) {
      event.preventDefault();
      return;
    }
    event.preventDefault();
    navigate(href);
  }

  return (
    <a aria-current={ariaCurrent} className={className} href={href} onClick={follow}>
      {children}
    </a>
  );
}
