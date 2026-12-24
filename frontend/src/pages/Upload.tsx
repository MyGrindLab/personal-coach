import { useRef, useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { useJob, useUpload } from '../api/hooks';
import type { Job, UploadAccepted } from '../api/types';
import { Card } from '../components/Card';
import { ExternalLink } from '../components/ExternalLink';
import { Field } from '../components/Field';
import { ErrorState } from '../components/AsyncState';
import { errorText } from '../i18n/errors';
import { checkUpload, MAX_UPLOAD_MB, UPLOAD_EXTENSIONS } from '../lib/uploads';
import { hapticNotify } from '../telegram';

const GARMIN_EXPORT_URL = 'https://www.garmin.com/account/datamanagement/exportdata/';

function JobStatus({ accepted, job }: { accepted: UploadAccepted; job: Job | undefined }) {
  const { t } = useTranslation();
  const status = job?.status ?? 'queued';
  let text: string;
  let className = 'muted';
  if (status === 'done') {
    text = t(accepted.kind === 'document' ? 'upload.job.doneDocument' : 'upload.job.doneActivity');
    className = 'success';
  } else if (status === 'failed') {
    text = t('upload.job.failed', { error: job?.last_error ?? '' });
    className = 'field__error';
  } else {
    text = t(`upload.job.${status}`);
  }
  return (
    <p className={className} role="status" aria-live="polite">
      {text}
    </p>
  );
}

export function UploadPage() {
  const { t } = useTranslation();
  const inputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const upload = useUpload();
  const job = useJob(upload.data?.job_id ?? null);
  const finished = job.data?.status === 'done' || job.data?.status === 'failed';

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!file) {
      setFileError(t('upload.errorNoFile'));
      return;
    }
    const problem = checkUpload(file);
    if (problem) {
      setFileError(
        problem === 'type' ? t('upload.errorType') : t('upload.errorSize', { mb: MAX_UPLOAD_MB }),
      );
      hapticNotify('error');
      return;
    }
    setFileError(null);
    upload.mutate(file, {
      onError: (error) => {
        hapticNotify('error');
        setFileError(errorText(t, error));
      },
    });
  };

  const reset = () => {
    upload.reset();
    setFile(null);
    setFileError(null);
    if (inputRef.current) inputRef.current.value = '';
  };

  return (
    <div className="page">
      <h1>{t('upload.title')}</h1>
      <p className="muted">{t('upload.intro')}</p>

      <section className="card">
        {upload.data ? (
          <>
            <JobStatus accepted={upload.data} job={job.data} />
            {job.error && <ErrorState error={job.error} onRetry={() => void job.refetch()} />}
            {(finished || job.error) && (
              <button type="button" className="button button--secondary" onClick={reset}>
                {t('upload.another')}
              </button>
            )}
          </>
        ) : (
          <form className="form" onSubmit={onSubmit} noValidate>
            <Field
              label={t('upload.fileLabel')}
              hint={t('upload.maxSize', { mb: MAX_UPLOAD_MB })}
              error={fileError}
            >
              {(props) => (
                <input
                  {...props}
                  ref={inputRef}
                  type="file"
                  accept={UPLOAD_EXTENSIONS.join(',')}
                  onChange={(e) => {
                    setFile(e.target.files?.[0] ?? null);
                    setFileError(null);
                  }}
                />
              )}
            </Field>
            <button type="submit" className="button" disabled={upload.isPending}>
              {upload.isPending ? t('upload.uploading') : t('upload.submit')}
            </button>
          </form>
        )}
      </section>

      <Card title={t('upload.whatTitle')}>
        <ul className="plain-list">
          <li>{t('upload.whatActivities')}</li>
          <li>{t('upload.whatDocs')}</li>
          <li>
            {t('upload.exportHint')}{' '}
            <ExternalLink href={GARMIN_EXPORT_URL}>{t('upload.exportLink')}</ExternalLink>
          </li>
        </ul>
      </Card>
    </div>
  );
}
