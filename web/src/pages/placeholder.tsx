export function Placeholder({ title }: { title: string }) {
  return (
    <div className="grid h-full place-items-center text-xs text-faint">
      {title}页面建设中
    </div>
  );
}
