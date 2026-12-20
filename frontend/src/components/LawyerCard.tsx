import type { Lawyer } from '../api/types';

interface LawyerCardProps {
  lawyer: Lawyer;
  active: boolean;
  onSelect: (lawyerId: string) => void;
}

/** 律师名册中的一行：无图片时显示姓名首字作为文字头像。 */
export default function LawyerCard({ lawyer, active, onSelect }: LawyerCardProps) {
  const initial = lawyer.name.trim().slice(0, 1) || '律';

  return (
    <button
      type="button"
      className={active ? 'roster-row active' : 'roster-row'}
      onClick={() => onSelect(lawyer.id)}
      aria-pressed={active}
      title={lawyer.tagline}
    >
      {lawyer.card_image ? (
        <img className="roster-avatar" src={lawyer.card_image} alt={lawyer.name} />
      ) : (
        <span className="roster-avatar" aria-hidden="true">
          {initial}
        </span>
      )}
      <span className="roster-body">
        <span className="roster-name">{lawyer.name}</span>
        <span className="roster-tagline">{lawyer.tagline}</span>
        <span className="roster-domain">{lawyer.domain.join(' · ') || '综合法律咨询'}</span>
      </span>
    </button>
  );
}
