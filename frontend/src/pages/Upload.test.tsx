import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { checkUpload } from '../lib/uploads';
import { mockState } from '../mocks/handlers';
import { server } from '../mocks/server';
import { renderWithProviders } from '../test/utils';
import { UploadPage } from './Upload';

describe('checkUpload', () => {
  it.each([
    ['run.FIT', 10, null],
    ['export.zip', 150 * 1024 * 1024, null],
    ['labs.jpeg', 10, null],
    ['notes.docx', 10, 'type'],
    ['big.zip', 201 * 1024 * 1024, 'size'],
  ])('%s (%i bytes) -> %s', (name, size, expected) => {
    expect(checkUpload({ name, size })).toBe(expected);
  });
});

describe('Upload page', () => {
  it('asks for a file before uploading', async () => {
    renderWithProviders(<UploadPage />, { route: '/upload' });
    await userEvent.click(screen.getByRole('button', { name: 'Upload' }));
    expect(await screen.findByText('Choose a file.')).toBeVisible();
  });

  it('rejects unsupported file types without uploading', async () => {
    renderWithProviders(<UploadPage />, { route: '/upload' });
    const input = screen.getByLabelText('File');
    await userEvent.upload(input, new File(['x'], 'notes.docx'), { applyAccept: false });
    await userEvent.click(screen.getByRole('button', { name: 'Upload' }));
    expect(await screen.findByText('This file type is not supported.')).toBeVisible();
  });

  it('uploads a file and follows the job until it is done', async () => {
    // jsdom's FormData can't be parsed by Node's fetch, so this handler skips the body;
    // the default mock handler parses it in the browser (VITE_USE_MOCKS).
    let auth: string | null = null;
    server.use(
      http.post('*/api/v1/uploads', ({ request }) => {
        auth = request.headers.get('Authorization');
        mockState.jobs.set(42, {
          id: 42,
          kind: 'activity_import',
          status: 'queued',
          last_error: null,
          polls: 0,
          willFail: false,
        });
        return HttpResponse.json({ job_id: 42, kind: 'activity_import' }, { status: 202 });
      }),
    );
    renderWithProviders(<UploadPage />, { route: '/upload' });
    await userEvent.upload(screen.getByLabelText('File'), new File(['fit'], 'run.fit'));
    await userEvent.click(screen.getByRole('button', { name: 'Upload' }));
    expect(
      await screen.findByText('Done. Workouts are imported.', {}, { timeout: 6000 }),
    ).toBeVisible();
    expect(screen.getByRole('button', { name: 'Upload another file' })).toBeVisible();
    expect(auth).toMatch(/^tma /);
  }, 10_000);

  it('shows why processing failed', async () => {
    server.use(
      http.post('*/api/v1/uploads', () => {
        mockState.jobs.set(43, {
          id: 43,
          kind: 'document',
          status: 'running',
          last_error: null,
          polls: 0,
          willFail: true,
        });
        return HttpResponse.json({ job_id: 43, kind: 'document' }, { status: 202 });
      }),
    );
    renderWithProviders(<UploadPage />, { route: '/upload' });
    await userEvent.upload(screen.getByLabelText('File'), new File(['%PDF'], 'labs.pdf'));
    await userEvent.click(screen.getByRole('button', { name: 'Upload' }));
    expect(
      await screen.findByText('Could not process the file: Could not read the file'),
    ).toBeVisible();
  });

  it('shows a server rejection such as 413', async () => {
    server.use(
      http.post('*/api/v1/uploads', () =>
        HttpResponse.json(
          { error: { code: 'payload_too_large', message: 'too big' } },
          { status: 413 },
        ),
      ),
    );
    renderWithProviders(<UploadPage />, { route: '/upload' });
    await userEvent.upload(screen.getByLabelText('File'), new File(['x'], 'export.zip'));
    await userEvent.click(screen.getByRole('button', { name: 'Upload' }));
    expect(await screen.findByText('The file is too large.')).toBeVisible();
  });
});
