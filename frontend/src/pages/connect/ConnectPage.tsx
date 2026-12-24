import { useTranslation } from 'react-i18next';
import { useMe } from '../../api/hooks';
import { QueryView } from '../../components/AsyncState';
import { GarminCard } from './GarminCard';
import { OpenAICard } from './OpenAICard';

export function ConnectPage() {
  const { t } = useTranslation();
  const me = useMe();
  return (
    <div className="page">
      <h1>{t('connect.title')}</h1>
      <p className="muted">{t('connect.intro')}</p>
      <QueryView query={me}>
        {(data) => (
          <>
            <OpenAICard connection={data.connections.openai} />
            <GarminCard connection={data.connections.garmin} />
          </>
        )}
      </QueryView>
    </div>
  );
}
