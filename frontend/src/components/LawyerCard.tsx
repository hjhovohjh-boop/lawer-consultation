import type { Lawyer } from '../api/types';

interface LawyerCardProps {
  lawyer: Lawyer;
  active: boolean;
  onSelect: (lawyerId: string) => void;
}

/** 律师名片：无图片时显示姓名首字作为文字头像。 */
export default function LawyerCard({ lawyer, active, onSelect }: LawyerCardProps) {
  const initial = lawyer.name.trim().slice(0, 1) || '律';

  return (
    <button
      type="button"
      className={active ? 'lawyer-card active' : 'lawyer-card'}
      onClick={() => onSelect(lawyer.id)}
      aria-pressed={active}
    >
      {lawyer.card_image ? (
        <img className="avatar avatar-image" src={lawyer.card_image} alt={lawyer.name} />
      ) : (
        <span className="avatar">{initial}</span>
      )}
      <span className="lawyer-body">
        <span className="lawyer-name">{lawyer.name}</span>
        <span className="lawyer-tagline">{lawyer.tagline}</span>
        <span className="lawyer-domain">{lawyer.domain.join(' · ') || '综合法律咨询'}</span>
      </span>
    </button>
  );
}
