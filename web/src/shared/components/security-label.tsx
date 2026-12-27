import type { Subject } from "@/shared/api/resources";

function securityParts(subject: Subject) {
  const security = "security" in subject ? subject.security : subject;
  return { name: security.name?.trim(), code: `${security.market}${security.code}` };
}

export function securityText(subject: Subject) {
  const { name, code } = securityParts(subject);
  return name ? `${name} ${code}` : code;
}

export function SecurityLabel({ security }: { security: Subject }) {
  const { name, code } = securityParts(security);
  return (
    <span className="font-semibold">
      {name && <><span>{name}</span>{" "}</>}
      <span className="font-mono whitespace-nowrap">{code}</span>
    </span>
  );
}
