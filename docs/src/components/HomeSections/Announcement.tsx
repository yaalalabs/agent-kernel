import React from 'react';
import Link from '@docusaurus/Link';
import clsx from 'clsx';
import styles from './announcement.module.css';

/* ─── Announcement ────────────────────────────────────────────────────────
   One line above the hero for the newest capability. Replace the text and the
   link when something newer ships; older items live in the docs changelog. */

export function Announcement(): JSX.Element {
  return (
    <aside className={styles.bar} aria-label="What is new">
      <div className={clsx('ak-container', styles.inner)}>
        <span className={clsx('ak-tag', styles.tag)}>New</span>
        <p className={styles.text}>
          <strong>Cost management.</strong>{' '}
          <span className={styles.detail}>
            Every model call billed to its user through LiteLLM, Agentgateway or Langfuse, with per-user budgets.
          </span>
        </p>
        {/* Cost management is only in the unreleased docs until the next release: drop `next` once it ships. */}
        <Link to="/docs/next/advanced/cost" className={clsx('ak-link', styles.link)}>
          <span className={styles.linkText}>Read more</span>
        </Link>
      </div>
    </aside>
  );
}
