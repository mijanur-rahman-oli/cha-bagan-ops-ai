// Hero scene drawn in code: Sylhet tea hills at dusk. Dusk sky, four ridges fading with distance, planted
// rows on the two front hills, one lit estate-office window. Every colour is a tone of the theme tokens
// (globals.css --landing-*), so the scene follows light/dark. Static, decorative, hidden from assistive tech.

const W = 1440;
const H = 640;
const STEP = 16;

type Wave = readonly [amplitude: number, period: number, phase: number];

interface Ridge {
  base: number;
  waves: readonly Wave[];
  fill: string;
  rows?: { gap: number; count: number; stroke: string };
}

function ridgeY(r: Ridge, x: number): number {
  return r.base + r.waves.reduce((y, [a, p, ph]) => y + a * Math.sin((x / p) * Math.PI * 2 + ph), 0);
}

function linePath(r: Ridge, offset = 0): string {
  const pts: string[] = [];
  for (let x = 0; x <= W; x += STEP) pts.push(`${x},${(ridgeY(r, x) + offset).toFixed(1)}`);
  return `M${pts.join(" L")}`;
}

function hillPath(r: Ridge): string {
  return `${linePath(r)} L${W},${H} L0,${H} Z`;
}

const RIDGES: readonly Ridge[] = [
  { base: 250, waves: [[34, 1100, 0.6], [14, 420, 1.9]], fill: "var(--landing-hill-1)" },
  { base: 330, waves: [[40, 900, 2.4], [12, 360, 0.3]], fill: "var(--landing-hill-2)" },
  {
    base: 420,
    waves: [[46, 1300, 4.1], [10, 300, 2.2]],
    fill: "var(--landing-hill-3)",
  },
  {
    base: 520,
    waves: [[38, 1000, 1.2], [9, 280, 3.6]],
    fill: "var(--landing-hill-4)",
    rows: { gap: 12, count: 10, stroke: "var(--landing-row)" },
  },
];

/** The far ridge as a closed path; reused for the closing section's horizon. */
export const RIDGE_PATH = hillPath(RIDGES[1]);
// Cropped to the ridge (its crest never rises above y=278), so a short strip still shows the skyline.
export const RIDGE_VIEWBOX = `0 270 ${W} ${H - 270}`;

// Estate office on the right shoulder of the third ridge.
const OFFICE_X = 1130;
const OFFICE_Y = ridgeY(RIDGES[2], OFFICE_X + 10);

export default function HeroBackdrop() {
  return (
    <div className="pointer-events-none absolute inset-0 -z-10" aria-hidden>
      <div
        className="absolute inset-0"
        style={{
          background:
            "linear-gradient(to bottom, var(--landing-sky-1) 0%, var(--landing-sky-2) 55%, var(--landing-sky-3) 100%)",
        }}
      />
      <svg
        className="absolute inset-x-0 bottom-0 h-[64%] w-full mask-[linear-gradient(to_right,rgb(0_0_0/0.55),#000_45%)]"
        viewBox={`0 0 ${W} ${H}`}
        preserveAspectRatio="xMidYMax slice"
        focusable="false"
      >
        <defs>
          {RIDGES.map((r, i) => (
            <clipPath key={i} id={`landing-hill-${i}`}>
              <path d={hillPath(r)} />
            </clipPath>
          ))}
          <linearGradient id="landing-mist" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" style={{ stopColor: "var(--background)", stopOpacity: 0 }} />
            <stop offset="0.5" style={{ stopColor: "var(--background)", stopOpacity: 0.55 }} />
            <stop offset="1" style={{ stopColor: "var(--background)", stopOpacity: 0 }} />
          </linearGradient>
        </defs>

        {RIDGES.map((r, i) => {
          const rows = r.rows;
          return (
            <g key={i}>
              <path d={hillPath(r)} style={{ fill: r.fill }} />
              {/* soft rim light along the crest separates each ridge from the one behind it */}
              {i > 0 && (
                <path
                  d={linePath(r)}
                  fill="none"
                  style={{ stroke: "var(--landing-sky-1)", strokeOpacity: 0.5 }}
                  strokeWidth="1.25"
                />
              )}
              {rows && (
                <g clipPath={`url(#landing-hill-${i})`} fill="none" style={{ stroke: rows.stroke, strokeOpacity: 0.5 }} strokeWidth="1">
                  {Array.from({ length: rows.count }, (_, k) => (
                    <path key={k} d={linePath(r, 8 + k * rows.gap + k * k * 0.35)} />
                  ))}
                </g>
              )}
              {/* mist settles in the valley in front of the two far ridges */}
              {i < 2 && <rect x="0" y={r.base + 10} width={W} height="90" fill="url(#landing-mist)" />}
              {i === 2 && (
                <g transform={`translate(${OFFICE_X} ${(OFFICE_Y - 12).toFixed(1)})`}>
                  <path d="M0 6 L10 0 L20 6 L20 14 L0 14 Z" style={{ fill: "var(--landing-hill-4)" }} />
                  <rect x="7" y="8" width="6" height="4" style={{ fill: "var(--landing-window)" }} />
                </g>
              )}
            </g>
          );
        })}
      </svg>
      <div className="absolute inset-x-0 bottom-0 h-24 bg-linear-to-b from-transparent to-background" />
    </div>
  );
}
