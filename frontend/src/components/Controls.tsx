// Adapted from EasyUI PressButton and AnimatedTabs (see frontend/LICENSE.easyui).
import { forwardRef, useId, type ReactNode } from 'react';
import { motion, useReducedMotion, type HTMLMotionProps } from 'motion/react';
import { LayoutGrid, List } from 'lucide-react';

const spring = { type: 'spring', stiffness: 510, damping: 34 } as const;

export const PressButton = forwardRef<HTMLButtonElement, HTMLMotionProps<'button'>>(
  function PressButton({ disabled, type = 'button', ...props }, ref) {
    const reduced = useReducedMotion();
    return <motion.button {...props} ref={ref} type={type} disabled={disabled}
      whileTap={disabled || reduced ? undefined : { scaleX: .975, scaleY: .955 }}
      transition={spring} />;
  },
);

const views = [
  { label: 'Grid', Icon: LayoutGrid },
  { label: 'List', Icon: List },
];

export function ViewSwitcher({ list, change }: { list: boolean; change: (list: boolean) => void }) {
  const id = useId();
  const reduced = useReducedMotion();
  return <div className="switcher" role="group" aria-label="Space layout">
    {views.map(({ label, Icon }, index) => {
      const selected = list === Boolean(index);
      return <PressButton key={label} aria-label={label + ' view'} aria-pressed={selected}
        onClick={() => change(Boolean(index))}>
        {selected && <motion.span className="indicator" layoutId={reduced ? undefined : id} transition={spring} />}
        <Icon />
      </PressButton>;
    })}
  </div>;
}

export function Reveal({ children }: { children: ReactNode }) {
  const reduced = useReducedMotion();
  return <motion.span initial={reduced ? false : { opacity: 0, y: 7 }}
    animate={{ opacity: 1, y: 0 }} transition={{ duration: .32, ease: [.2,.8,.2,1] }}>
    {children}
  </motion.span>;
}
