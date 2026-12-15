import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** 原语的状态由 Base UI 在渲染时提供，不能把回调直接交给 clsx。 */
export function cnState<State>(
  className: string | ((state: State) => string | undefined) | undefined,
  ...defaults: ClassValue[]
) {
  return typeof className === "function"
    ? (state: State) => cn(defaults, className(state))
    : cn(defaults, className);
}
