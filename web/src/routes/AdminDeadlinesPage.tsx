import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';

import {
  ApiError,
  cancelDeadline,
  createDeadline,
  listDeadlines,
  replaceDeadline,
} from '../api/client';
import { BRANCHES, STUDY_YEARS } from '../api/types';
import type { Branch, Deadline, StudyYear } from '../api/types';
import { EmptyState, ErrorBanner, Loading, SuccessBanner } from '../components/Feedback';
import { Field, fieldAria } from '../components/Field';
import {
  formatIstDateTime,
  istLocalInputToUtcIso,
  utcIsoToIstLocalInput,
} from '../lib/datetime';

/** "CSE · Year 3", "All branches · Year 3", "CSE · All years", "Everyone". */
export function describeAudience(branch: string, studyYear: string): string {
  const branchText = branch === '' ? 'All branches' : branch;
  const yearText = studyYear === '' ? 'All years' : `Year ${studyYear}`;
  if (branch === '' && studyYear === '') {
    return 'Everyone';
  }
  return `${branchText} · ${yearText}`;
}

interface FormState {
  title: string;
  description: string;
  dueAtLocal: string;
  branch: string;
  studyYear: string;
}

const EMPTY_FORM: FormState = {
  title: '',
  description: '',
  dueAtLocal: '',
  branch: '',
  studyYear: '',
};

function audienceOf(deadline: Deadline): string {
  return describeAudience(
    deadline.branch ?? '',
    deadline.study_year_at_creation === null ? '' : String(deadline.study_year_at_creation),
  );
}

export function AdminDeadlinesPage(): JSX.Element {
  const [deadlines, setDeadlines] = useState<Deadline[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [showCancelled, setShowCancelled] = useState(false);

  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoadError(null);
    setDeadlines(null);
    try {
      setDeadlines(await listDeadlines(showCancelled ? { status: 'cancelled' } : undefined));
    } catch (error) {
      setLoadError(
        error instanceof ApiError ? error.message : 'Could not load deadlines. Try again.',
      );
    }
  }, [showCancelled]);

  useEffect(() => {
    void load();
  }, [load]);

  const resetForm = (): void => {
    setForm(EMPTY_FORM);
    setEditingId(null);
    setFieldErrors({});
    setFormError(null);
  };

  const startEdit = (deadline: Deadline): void => {
    setEditingId(deadline.id);
    setForm({
      title: deadline.title,
      description: deadline.description,
      dueAtLocal: utcIsoToIstLocalInput(deadline.due_at),
      branch: deadline.branch ?? '',
      studyYear:
        deadline.study_year_at_creation === null ? '' : String(deadline.study_year_at_creation),
    });
    setFieldErrors({});
    setFormError(null);
    setNotice(null);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    setFormError(null);
    setFieldErrors({});
    setNotice(null);

    const errors: Record<string, string> = {};
    if (form.title.trim() === '') errors['title'] = 'Enter a title.';
    if (form.dueAtLocal === '') errors['due_at'] = 'Choose the deadline date and time.';
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      return;
    }

    const payload = {
      title: form.title.trim(),
      description: form.description.trim(),
      due_at: istLocalInputToUtcIso(form.dueAtLocal),
      branch: form.branch === '' ? null : (form.branch as Branch),
      study_year: form.studyYear === '' ? null : (Number(form.studyYear) as StudyYear),
    };

    setSaving(true);
    try {
      if (editingId === null) {
        const created = await createDeadline(payload);
        setNotice(`Created "${created.title}" and queued its reminders.`);
      } else {
        const updated = await replaceDeadline(editingId, payload);
        setNotice(
          `Saved "${updated.title}". It is now at version ${updated.version}; a date or audience ` +
            'change replaces the unsent reminders.',
        );
      }
      resetForm();
      await load();
    } catch (error) {
      if (error instanceof ApiError) {
        const fields = error.fieldErrors;
        if (Object.keys(fields).length > 0) {
          setFieldErrors(fields);
        } else {
          setFormError(error.message);
        }
      } else {
        setFormError('Could not reach the server. Try again.');
      }
    } finally {
      setSaving(false);
    }
  };

  const handleCancel = async (deadline: Deadline): Promise<void> => {
    setNotice(null);
    setFormError(null);
    try {
      const response = await cancelDeadline(deadline.id);
      setNotice(response.message);
      await load();
    } catch (error) {
      setFormError(
        error instanceof ApiError ? error.message : 'Could not cancel that deadline.',
      );
    }
  };

  return (
    <main className="page">
      <h1>Manage deadlines</h1>
      <p className="page__lede">
        Times are entered and shown in IST. Creating a deadline queues reminders for 7 days and 1
        day before it.
      </p>

      {notice ? <SuccessBanner message={notice} /> : null}
      {formError ? <ErrorBanner message={formError} /> : null}

      <form onSubmit={handleSubmit} noValidate className="admin-form">
        <h2>{editingId === null ? 'Add a deadline' : `Edit deadline #${editingId}`}</h2>

        <Field id="title" label="Title" error={fieldErrors['title']}>
          <input
            {...fieldAria('title', fieldErrors['title'])}
            type="text"
            value={form.title}
            onChange={(event) => setForm({ ...form, title: event.target.value })}
          />
        </Field>

        <Field id="description" label="Details (optional)" error={fieldErrors['description']}>
          <textarea
            {...fieldAria('description', fieldErrors['description'])}
            rows={3}
            value={form.description}
            onChange={(event) => setForm({ ...form, description: event.target.value })}
          />
        </Field>

        <Field
          id="due_at"
          label="Due at (IST)"
          error={fieldErrors['due_at']}
          hint="Entered as Indian Standard Time, whatever your computer's zone is."
        >
          <input
            {...fieldAria('due_at', fieldErrors['due_at'])}
            type="datetime-local"
            value={form.dueAtLocal}
            onChange={(event) => setForm({ ...form, dueAtLocal: event.target.value })}
          />
        </Field>

        <div className="admin-form__cohort">
          <Field id="branch" label="Branch" error={fieldErrors['branch']}>
            <select
              {...fieldAria('branch', fieldErrors['branch'])}
              value={form.branch}
              onChange={(event) => setForm({ ...form, branch: event.target.value })}
            >
              <option value="">All branches</option>
              {BRANCHES.map((option) => (
                <option key={option} value={option}>
                  {option}
                </option>
              ))}
            </select>
          </Field>

          <Field id="study_year" label="Year" error={fieldErrors['study_year']}>
            <select
              {...fieldAria('study_year', fieldErrors['study_year'])}
              value={form.studyYear}
              onChange={(event) => setForm({ ...form, studyYear: event.target.value })}
            >
              <option value="">All years</option>
              {STUDY_YEARS.map((option) => (
                <option key={option} value={option}>
                  Year {option}
                </option>
              ))}
            </select>
          </Field>
        </div>

        <p className="admin-form__audience">
          This will remind: <strong>{describeAudience(form.branch, form.studyYear)}</strong>
        </p>

        <div className="admin-form__actions">
          <button type="submit" className="button" disabled={saving}>
            {saving ? 'Saving…' : editingId === null ? 'Create deadline' : 'Save changes'}
          </button>
          {editingId !== null ? (
            <button type="button" className="button button--secondary" onClick={resetForm}>
              Cancel edit
            </button>
          ) : null}
        </div>
      </form>

      <div className="admin-list__header">
        <h2>{showCancelled ? 'Cancelled deadlines' : 'Active deadlines'}</h2>
        <button
          type="button"
          className="button button--secondary"
          onClick={() => setShowCancelled(!showCancelled)}
        >
          {showCancelled ? 'Show active' : 'Show cancelled'}
        </button>
      </div>

      {loadError ? <ErrorBanner message={loadError} onRetry={() => void load()} /> : null}
      {deadlines === null && loadError === null ? <Loading label="Loading deadlines…" /> : null}

      {deadlines !== null && deadlines.length === 0 ? (
        <EmptyState>
          <p>{showCancelled ? 'Nothing cancelled.' : 'No active deadlines yet.'}</p>
        </EmptyState>
      ) : null}

      {deadlines !== null && deadlines.length > 0 ? (
        <table className="table">
          <thead>
            <tr>
              <th>Title</th>
              <th>Due (IST)</th>
              <th>Audience</th>
              <th>Version</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {deadlines.map((deadline) => (
              <tr key={deadline.id}>
                <td>{deadline.title}</td>
                <td>{formatIstDateTime(deadline.due_at)}</td>
                <td>{audienceOf(deadline)}</td>
                <td>v{deadline.version}</td>
                <td>
                  {deadline.status === 'active' ? (
                    <div className="table__actions">
                      <button
                        type="button"
                        className="button button--secondary"
                        onClick={() => startEdit(deadline)}
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        className="button button--danger"
                        onClick={() => void handleCancel(deadline)}
                      >
                        Cancel
                      </button>
                    </div>
                  ) : (
                    <span className="table__muted">Cancelled</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </main>
  );
}
