import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function cnState<State>(
  className: string | ((state: State) => string | undefined) | undefined,
  ...defaults: ClassValue[]
) {
  return typeof className === "function"
    ? (state: State) => cn(defaults, className(state))
    : cn(defaults, className);
}
