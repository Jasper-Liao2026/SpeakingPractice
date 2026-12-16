import { useEffect, useRef } from "react";

export function Avatar() {
  const face = useRef<SVGSVGElement>(null);
  const eyes = useRef<SVGGElement>(null);

  useEffect(() => {
    const avatar = face.current!;
    const gaze = eyes.current!;
    let frame = 0;

    function follow(event: PointerEvent) {
      if (event.pointerType !== "mouse") return;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const box = avatar.getBoundingClientRect();
        const dx = event.clientX - box.left - box.width / 2;
        const dy = event.clientY - box.top - box.height / 2;
        // 近处平滑跟随，远处限制位移，让双眼始终留在脸内。
        const distance = Math.hypot(dx, dy, box.width);
        gaze.style.transform = `translate(${(dx / distance) * 10}px, ${(dy / distance) * 6}px)`;
      });
    }

    function reset() {
      cancelAnimationFrame(frame);
      gaze.style.removeProperty("transform");
    }

    window.addEventListener("pointermove", follow);
    document.documentElement.addEventListener("pointerleave", reset);
    window.addEventListener("blur", reset);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("pointermove", follow);
      document.documentElement.removeEventListener("pointerleave", reset);
      window.removeEventListener("blur", reset);
    };
  }, []);

  return (
    <svg
      ref={face}
      className="avatar"
      viewBox="0 0 120 120"
      role="img"
      aria-label="Mia"
    >
      <defs>
        <radialGradient id="orb" cx="36%" cy="24%" r="80%">
          <stop stopColor="#fff" />
          <stop offset=".45" stopColor="#f5f5f5" />
          <stop offset=".8" stopColor="#dedede" />
          <stop offset="1" stopColor="#bcbcbc" />
        </radialGradient>
      </defs>
      <circle cx="60" cy="60" r="59" fill="url(#orb)" stroke="#d6d6d6" />
      <path
        d="M20 32Q38 4 72 9"
        fill="none"
        stroke="white"
        strokeWidth="3"
        strokeLinecap="round"
      />
      <g ref={eyes} className="eyes" fill="#111">
        <rect x="36" y="50" width="10" height="19" rx="5" />
        <rect x="74" y="50" width="10" height="19" rx="5" />
      </g>
    </svg>
  );
}
