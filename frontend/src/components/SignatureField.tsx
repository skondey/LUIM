import { useEffect, useRef } from 'react';
import SignaturePad from 'signature_pad';
import type { SignatureMethod } from '../consent/validation';

interface SignatureFieldProps {
  id: string;
  value: string | null;
  typedName: string;
  invalid: boolean;
  describedBy?: string;
  onChange: (dataUrl: string | null, method: SignatureMethod) => void;
}

const INK = '#0f172a';

/**
 * Signature canvas (signature_pad). Keyboard-only users can adopt their typed
 * name as a signature, which renders it onto the same canvas.
 */
export default function SignatureField({ id, value, typedName, invalid, describedBy, onChange }: SignatureFieldProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const padRef = useRef<SignaturePad | null>(null);
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const pad = new SignaturePad(canvas, { penColor: INK, backgroundColor: 'rgb(255,255,255)' });
    padRef.current = pad;

    const resize = () => {
      const ratio = Math.max(window.devicePixelRatio || 1, 1);
      const strokes = pad.toData();
      canvas.width = canvas.offsetWidth * ratio;
      canvas.height = canvas.offsetHeight * ratio;
      canvas.getContext('2d')?.scale(ratio, ratio);
      pad.clear();
      pad.fromData(strokes);
    };
    resize();
    window.addEventListener('resize', resize);

    const onEnd = () => {
      onChangeRef.current(pad.isEmpty() ? null : pad.toDataURL('image/png'), 'drawn');
    };
    pad.addEventListener('endStroke', onEnd);

    return () => {
      pad.removeEventListener('endStroke', onEnd);
      pad.off();
      window.removeEventListener('resize', resize);
      padRef.current = null;
    };
  }, []);

  const clear = () => {
    padRef.current?.clear();
    onChange(null, 'drawn');
  };

  const adoptTypedName = () => {
    const canvas = canvasRef.current;
    const pad = padRef.current;
    const name = typedName.trim();
    if (!canvas || !pad || !name) return;
    pad.clear();
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.save();
    ctx.fillStyle = INK;
    ctx.font = 'italic 500 32px Fraunces, Georgia, serif';
    ctx.textBaseline = 'middle';
    ctx.fillText(name, 16, canvas.offsetHeight / 2, canvas.offsetWidth - 32);
    ctx.restore();
    onChange(canvas.toDataURL('image/png'), 'typed');
  };

  return (
    <div>
      <canvas
        id={id}
        ref={canvasRef}
        role="img"
        aria-label="Signature area. Draw your signature with a mouse, finger or stylus."
        aria-describedby={describedBy}
        aria-invalid={invalid || undefined}
        className={`h-40 w-full touch-none rounded-md border-2 bg-white ${invalid ? 'border-red-700' : 'border-slate-400'}`}
      />
      <div className="mt-2 flex flex-wrap gap-2">
        <button type="button" className="btn-secondary" onClick={clear}>
          Clear signature
        </button>
        <button type="button" className="btn-secondary" onClick={adoptTypedName} disabled={!typedName.trim()}>
          Use my typed name as signature
        </button>
        <span className="self-center text-sm text-slate-600" aria-live="polite">
          {value ? 'Signature captured.' : 'No signature yet.'}
        </span>
      </div>
    </div>
  );
}
