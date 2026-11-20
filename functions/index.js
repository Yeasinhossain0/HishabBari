'use strict';
const crypto = require('node:crypto');
const { onRequest } = require('firebase-functions/v2/https');
const { defineSecret } = require('firebase-functions/params');
const { initializeApp } = require('firebase-admin/app');
const { getAuth } = require('firebase-admin/auth');
const { getFirestore, FieldValue } = require('firebase-admin/firestore');
const logger = require('firebase-functions/logger');
initializeApp();
const db = getFirestore();
const SMS_PROVIDER_URL = defineSecret('SMS_PROVIDER_URL');
const SMS_PROVIDER_API_KEY = defineSecret('SMS_PROVIDER_API_KEY');
const SMS_ALLOWED_UIDS = defineSecret('SMS_ALLOWED_UIDS');
const SMS_ALLOWED_ORIGINS = defineSecret('SMS_ALLOWED_ORIGINS');
const MAX_MESSAGES_PER_BATCH = 50;
const MAX_MESSAGES_PER_USER_PER_DAY = 100;

function safeProviderUrl(raw) {
  let u;
  try { u = new URL(raw); } catch (_) { return null; }
  if (u.protocol !== 'https:' || u.username || u.password) return null;
  const h = u.hostname.toLowerCase();
  if (h === 'localhost' || h.endsWith('.local') || h === '::1' || /^127\./.test(h) || /^10\./.test(h) || /^192\.168\./.test(h) || /^169\.254\./.test(h) || /^172\.(1[6-9]|2\d|3[01])\./.test(h)) return null;
  return u;
}
function docKey(uid, clientMessageId) {
  return crypto.createHash('sha256').update(`${uid}:${clientMessageId}`).digest('hex');
}
function allowedList(secret) { return String(secret.value() || '').split(',').map(x => x.trim()).filter(Boolean); }
function sendJson(res, status, body) { return res.status(status).set('Cache-Control', 'no-store').json(body); }
function dhakaDayKey(date = new Date()) {
  try {
    const parts = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Dhaka', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(date);
    const y = parts.find(p => p.type === 'year')?.value, m = parts.find(p => p.type === 'month')?.value, d = parts.find(p => p.type === 'day')?.value;
    if (y && m && d) return `${y}-${m}-${d}`;
  } catch (_) { }
  const d = new Date(date.getTime() + 6 * 3600000);
  return d.toISOString().slice(0, 10);
}

exports.sendSmsBatch = onRequest({
  cors: false,
  maxInstances: 3,
  timeoutSeconds: 300,
  memory: '256MiB',
  secrets: [SMS_PROVIDER_URL, SMS_PROVIDER_API_KEY, SMS_ALLOWED_UIDS, SMS_ALLOWED_ORIGINS]
}, async (req, res) => {
  const origin = String(req.headers.origin || '');
  const origins = allowedList(SMS_ALLOWED_ORIGINS);
  if (origin && origins.includes(origin)) {
    res.set('Access-Control-Allow-Origin', origin);
    res.set('Vary', 'Origin');
    res.set('Access-Control-Allow-Headers', 'Authorization, Content-Type');
    res.set('Access-Control-Allow-Methods', 'POST, OPTIONS');
  }
  res.set('Cache-Control', 'no-store');
  if (req.method === 'OPTIONS') return origin && origins.includes(origin) ? res.status(204).send('') : res.status(403).json({ error: 'Origin not allowed' });
  if (req.method !== 'POST') return sendJson(res, 405, { error: 'POST required' });
  if (!origin || !origins.includes(origin)) return sendJson(res, 403, { error: 'Origin not allowed; configure SMS_ALLOWED_ORIGINS' });

  const authHeader = String(req.headers.authorization || '');
  if (!authHeader.startsWith('Bearer ')) return sendJson(res, 401, { error: 'Firebase login required' });
  let decoded;
  try { decoded = await getAuth().verifyIdToken(authHeader.slice(7)); }
  catch (_) { return sendJson(res, 401, { error: 'Invalid or expired Firebase token' }); }
  const allowedUids = allowedList(SMS_ALLOWED_UIDS);
  if (!allowedUids.length || !allowedUids.includes(decoded.uid)) return sendJson(res, 403, { error: 'This account is not authorized to send SMS' });

  const body = req.body || {};
  if (!Array.isArray(body.messages) || body.messages.length < 1 || body.messages.length > MAX_MESSAGES_PER_BATCH) return sendJson(res, 400, { error: `messages must contain 1..${MAX_MESSAGES_PER_BATCH} items` });
  const providerUrl = safeProviderUrl(SMS_PROVIDER_URL.value());
  const apiKey = String(SMS_PROVIDER_API_KEY.value() || '');
  if (!providerUrl || !apiKey) return sendJson(res, 503, { error: 'SMS provider secrets are missing or URL is not a valid public HTTPS URL' });

  const dayKey = dhakaDayKey(new Date());
  const rateRef = db.collection('smsRateLimits').doc(`${decoded.uid}_${dayKey}`);
  const results = new Array(body.messages.length);
  const candidates = [];
  const seenIds = new Set();

  // Validate the complete batch before reserving any rate-limit capacity.
  body.messages.forEach((item, index) => {
    const to = String(item.to || '').trim();
    const message = String(item.message || '').trim();
    const clientMessageId = String(item.clientMessageId || '').slice(0, 160);
    const normalizedTo = to.replace(/[\s()-]/g, '');
    if (!/^\+?[0-9]{8,15}$/.test(normalizedTo) || !message || message.length > 1000 || !/^[A-Za-z0-9._:-]{8,160}$/.test(clientMessageId)) {
      results[index] = { clientMessageId, success: false, status: 'failed', error: 'Invalid phone/message/id' };
      return;
    }
    if (seenIds.has(clientMessageId)) {
      results[index] = { clientMessageId, success: false, status: 'duplicate-blocked', error: 'Duplicate clientMessageId within this batch' };
      return;
    }
    seenIds.add(clientMessageId);
    candidates.push({ index, item, normalizedTo, message, clientMessageId, requestRef: db.collection('smsRequests').doc(docKey(decoded.uid, clientMessageId)) });
  });

  // Reserve all new request IDs and daily capacity in one transaction.
  let reservations;
  try {
    reservations = await db.runTransaction(async tx => {
      const refs = candidates.map(x => x.requestRef);
      const snaps = await tx.getAll(rateRef, ...refs);
      const rateSnap = snaps[0];
      const existingSnaps = snaps.slice(1);
      const count = Number(rateSnap.exists ? rateSnap.data().count || 0 : 0);
      let accepted = 0;
      const decisions = candidates.map((candidate, i) => {
        const existing = existingSnaps[i];
        if (existing.exists) {
          const prior = existing.data() || {};
          const leaseUntil = Number(prior.leaseUntil || 0);
          if (prior.status === 'processing' && leaseUntil > 0 && leaseUntil < Date.now()) {
            tx.update(candidate.requestRef, {
              status: 'unknown',
              error: 'Processing lease expired; provider acceptance is uncertain. Inspect provider dashboard before any retry.',
              leaseUntil: FieldValue.delete(),
              updatedAt: FieldValue.serverTimestamp()
            });
            return { candidate, duplicate: true, prior: { ...prior, status: 'unknown' } };
          }
          return { candidate, duplicate: true, prior };
        }
        if (count + accepted + 1 > MAX_MESSAGES_PER_USER_PER_DAY) return { candidate, limited: true };
        accepted++;
        return { candidate, reserved: true };
      });
      if (accepted) {
        tx.set(rateRef, { uid: decoded.uid, date: dayKey, count: count + accepted, updatedAt: FieldValue.serverTimestamp() }, { merge: true });
        for (const decision of decisions) {
          if (decision.reserved) tx.create(decision.candidate.requestRef, {
            uid: decoded.uid, clientMessageId: decision.candidate.clientMessageId,
            status: 'processing', createdAt: FieldValue.serverTimestamp(),
            batchId: String(body.batchId || ''), leaseUntil: Date.now() + 360000
          });
        }
      }
      return decisions;
    });
  } catch (e) {
    logger.error('SMS batch reservation failed', { uid: decoded.uid, error: String(e) });
    return sendJson(res, 503, { batchId: String(body.batchId || ''), error: 'Could not safely reserve SMS batch; no provider requests were started. Check logs before retrying.' });
  }

  for (const decision of reservations) {
    const { candidate, duplicate, prior, limited } = decision;
    if (duplicate) results[candidate.index] = { clientMessageId: candidate.clientMessageId, success: false, status: 'duplicate-blocked', error: `Request ID already used (previous status: ${prior.status || 'unknown'}); use provider dashboard before any retry` };
    else if (limited) results[candidate.index] = { clientMessageId: candidate.clientMessageId, success: false, status: 'rate-limited', error: `Daily limit of ${MAX_MESSAGES_PER_USER_PER_DAY} messages reached` };
  }

  // Keep provider traffic bounded. A provider timeout is recorded as unknown,
  // never as a safe-to-retry failure, to prevent accidental duplicate SMS.
  const concurrency = 5;
  const providerTimeoutMs = 15000;
  const sendOne = async decision => {
    const c = decision.candidate;
    try {
      const r = await fetch(providerUrl.toString(), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${apiKey}`, 'Idempotency-Key': c.clientMessageId },
        body: JSON.stringify({ to: c.normalizedTo, message: c.message, clientMessageId: c.clientMessageId, userId: decoded.uid }),
        signal: AbortSignal.timeout(providerTimeoutMs)
      });
      let data = {}; try { data = await r.json(); } catch (_) { }
      let definitiveFailure = false;
      let result;
      if (r.ok) {
        result = { clientMessageId: c.clientMessageId, success: true, status: String(data.status || 'accepted').slice(0, 40), messageId: data.messageId || data.id || null };
      } else {
        if (r.status >= 400 && r.status < 500 && r.status !== 408 && r.status !== 429) definitiveFailure = true;
        result = { clientMessageId: c.clientMessageId, success: false, status: 'failed', error: String(data.error || `Provider HTTP ${r.status}`).slice(0, 250), definitiveFailure };
      }
      await c.requestRef.set({ status: result.status, providerMessageId: result.messageId || null, error: result.error || null, leaseUntil: FieldValue.delete(), updatedAt: FieldValue.serverTimestamp() }, { merge: true });
      results[c.index] = result;
    } catch (e) {
      await c.requestRef.set({ status: 'unknown', error: 'Network/provider response uncertain; inspect provider dashboard before retrying', leaseUntil: FieldValue.delete(), updatedAt: FieldValue.serverTimestamp() }, { merge: true }).catch(() => { });
      logger.error('SMS provider request uncertain', { uid: decoded.uid, clientMessageId: c.clientMessageId, error: String(e) });
      results[c.index] = { clientMessageId: c.clientMessageId, success: false, status: 'unknown', error: 'Provider result uncertain; check provider dashboard before retrying' };
    }
  };
  const accepted = reservations.filter(x => x.reserved);
  for (let i = 0; i < accepted.length; i += concurrency) {
    await Promise.all(accepted.slice(i, i + concurrency).map(sendOne));
  }
  const definitiveRefund = results.filter(r => r && r.definitiveFailure === true).length;
  if (definitiveRefund > 0) {
    try {
      await db.runTransaction(async tx => {
        const snap = await tx.get(rateRef);
        if (snap.exists) {
          const cur = Number(snap.data()?.count || 0);
          const next = Math.max(0, cur - definitiveRefund);
          tx.update(rateRef, { count: next, updatedAt: FieldValue.serverTimestamp() });
        }
      });
      logger.info('Reconciled SMS quota for definitive provider rejections', { uid: decoded.uid, refunded: definitiveRefund });
    } catch (err) {
      logger.warn('Failed to reconcile definitive failure quota refund', { error: String(err) });
    }
  }
  return sendJson(res, 200, { batchId: String(body.batchId || ''), results });
});

// V7.1.15/V7.1.18: secure, owner-scoped SMS history cleanup. Consistent month resolution.
const SMS_HISTORY_DELETE_SAFE_STATUSES = new Set(['sent', 'failed', 'cancelled']);
const SMS_HISTORY_DELETE_MAX_DOCS = 400;
function smsHistoryMonthValid(value) { return typeof value === 'string' && /^\d{4}-(0[1-9]|1[0-2])$/.test(value) && Number(value.slice(0, 4)) > 0; }
function smsHistoryOwnerMatches(data, uid) { return !data || !data.uid || data.uid === uid; }
function smsHistoryMessageSafe(data) {
  if (!data || !SMS_HISTORY_DELETE_SAFE_STATUSES.has(String(data.status || '').toLowerCase())) return false;
  if (data.maybeSent === true || data.retryOf || data.retryMessageId || data.retryParentId || data.retryBatchId || data.isRetry === true || Number(data.retryCount || 0) > 0 || Number(data.retryAttempt || 0) > 0) return false;
  if (String(data.batchId || '').startsWith('smsb_retry_')) return false;
  return true;
}
function smsHistoryBatchSafe(data) {
  if (!data) return false;
  const status = String(data.status || '').toLowerCase(), control = String(data.control || '').toLowerCase();
  if (!['completed', 'cancelled'].includes(status)) return false;
  const allowedControls = status === 'completed' ? ['', 'running', 'completed', 'cancelled'] : ['', 'completed', 'cancelled'];
  return allowedControls.includes(control);
}

function monthFromSmsDate(value) {
  if (value === null || value === undefined || value === '') return '';
  try {
    let date = null;

    if (value instanceof Date) {
      date = value;
    } else if (value && typeof value === 'object') {
      if (typeof value.toDate === 'function') {
        date = value.toDate();
      } else {
        const sec = Number(value._seconds ?? value.seconds);
        if (Number.isFinite(sec) && sec > 0) {
          date = new Date(sec * 1000);
        }
      }
    } else if (typeof value === 'number') {
      if (Number.isFinite(value) && value > 0) {
        date = new Date(value < 1e11 ? value * 1000 : value);
      }
    } else if (typeof value === 'string') {
      const s = value.trim();
      const iso = /^(\d{4})-(0[1-9]|1[0-2])(?:-(0[1-9]|[12]\d|3[01])(?:T(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,3})?)?(?:Z|[+-](?:0\d|1[0-3]):[0-5]\d|[+-]14:00)?)?)?$/;

      const match = s.match(iso);
      if (match) {
        const year = Number(match[1]);
        const month = Number(match[2]);
        const day = match[3] ? Number(match[3]) : 1;
        const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();

        if (year > 0 && day <= daysInMonth) {
          const normalized = s.length === 7
            ? `${s}-01`
            : (s.includes('T') && !/(?:Z|[+-]\d{2}:\d{2})$/i.test(s)
              ? `${s}+06:00`
              : s);
          date = new Date(normalized);
        }
      } else if (/^\d{9,13}$/.test(s)) {
        const num = Number(s);
        date = new Date(num < 1e11 ? num * 1000 : num);
      }
    }

    if (!date || !Number.isFinite(date.getTime())) return '';

    const parts = new Intl.DateTimeFormat('en-CA', {
      timeZone: 'Asia/Dhaka',
      year: 'numeric',
      month: '2-digit'
    }).formatToParts(date);

    const year = parts.find(x => x.type === 'year')?.value;
    const month = parts.find(x => x.type === 'month')?.value;

    if (!year || !month) return '';

    const ym = `${year}-${month}`;
    return smsHistoryMonthValid(ym) ? ym : '';
  } catch (_) {
    return '';
  }
}

function resolveSmsMonth(record, parentBatch = null) {
  if (!record) return '';
  if (smsHistoryMonthValid(record.month)) return record.month;
  if (parentBatch && smsHistoryMonthValid(parentBatch.month)) return parentBatch.month;
  for (const recordTs of [record.queuedAt, record.sentAt, record.createdAtClient, record.createdAt, record.scheduledAt, record.sendAfter]) {
    const derivedRecord = monthFromSmsDate(recordTs);
    if (derivedRecord) return derivedRecord;
  }
  if (parentBatch) {
    for (const batchTs of [parentBatch.queuedAt, parentBatch.sentAt, parentBatch.createdAtClient, parentBatch.createdAt, parentBatch.scheduledAt]) {
      const derivedBatch = monthFromSmsDate(batchTs);
      if (derivedBatch) return derivedBatch;
    }
  }
  return '';
}
async function smsHistoryDeleteTransaction(uid, month, batchDocRef, messageRefs, deleteBatchDoc = false, readFullBatch = false) {
  return db.runTransaction(async tx => {
    let batchSnap = null, msgSnaps = [];
    if (batchDocRef) batchSnap = await tx.get(batchDocRef);
    const b = batchSnap && batchSnap.exists ? (batchSnap.data() || {}) : null;
    const bMonth = b ? (resolveSmsMonth(b, null) || '') : '';
    if (batchSnap && batchSnap.exists && bMonth !== month) return { skipped: true, reason: 'batch-month-mismatch' };
    if (readFullBatch && batchDocRef) {
      const userDoc = batchDocRef.parent.parent;
      const querySnap = await tx.get(userDoc.collection('smsMessages').where('batchId', '==', batchDocRef.id));
      msgSnaps = querySnap.docs;
    } else {
      msgSnaps = await tx.getAll(...messageRefs);
    }
    if (batchSnap && batchSnap.exists) {
      if (!smsHistoryOwnerMatches(b, uid) || !smsHistoryBatchSafe(b)) return { skipped: true, reason: 'batch-not-safe' };
      if (!deleteBatchDoc) return { skipped: true, reason: 'batch-exists-for-orphan-group' };
    }
    if (msgSnaps.length > SMS_HISTORY_DELETE_MAX_DOCS - (batchSnap?.exists && deleteBatchDoc ? 1 : 0)) return { skipped: true, reason: 'group-too-large' };
    const messages = msgSnaps.filter(s => s.exists).map(s => s.data() || {});
    if (messages.some(m => resolveSmsMonth(m, b) !== month || !smsHistoryOwnerMatches(m, uid) || !smsHistoryMessageSafe(m))) return { skipped: true, reason: 'message-not-safe' };
    if (batchSnap && batchSnap.exists && deleteBatchDoc) tx.delete(batchDocRef);
    msgSnaps.forEach(s => { if (s.exists) tx.delete(s.ref); });
    return { deletedBatches: batchSnap && batchSnap.exists && deleteBatchDoc ? 1 : 0, deletedMessages: msgSnaps.filter(s => s.exists).length };
  });
}
exports.deleteSmsHistoryMonth = onRequest({ cors: false, maxInstances: 2, timeoutSeconds: 120, memory: '256MiB', secrets: [SMS_ALLOWED_ORIGINS] }, async (req, res) => {
  const origin = String(req.headers.origin || ''), origins = allowedList(SMS_ALLOWED_ORIGINS);
  if (origin && origins.includes(origin)) {
    res.set('Access-Control-Allow-Origin', origin); res.set('Vary', 'Origin');
    res.set('Access-Control-Allow-Headers', 'Authorization, Content-Type'); res.set('Access-Control-Allow-Methods', 'POST, OPTIONS');
  }
  res.set('Cache-Control', 'no-store');
  if (req.method === 'OPTIONS') return origin && origins.includes(origin) ? res.status(204).send('') : sendJson(res, 403, { error: 'Origin not allowed' });
  if (req.method !== 'POST') return sendJson(res, 405, { error: 'POST required' });
  if (!origin || !origins.includes(origin)) return sendJson(res, 403, { error: 'Origin not allowed' });
  const header = String(req.headers.authorization || '');
  if (!header.startsWith('Bearer ')) return sendJson(res, 401, { error: 'Firebase login required' });
  let decoded;
  try { decoded = await getAuth().verifyIdToken(header.slice(7), true); }
  catch (_) { return sendJson(res, 401, { error: 'Invalid, expired, or revoked Firebase token' }); }
  const body = req.body || {}, month = body.month;
  if (!smsHistoryMonthValid(month)) return sendJson(res, 400, { error: 'Valid YYYY-MM month required' });
  if (body.exportAcknowledged !== true) return sendJson(res, 400, { error: 'CSV export acknowledgement required before deletion' });
  const uid = decoded.uid, userRoot = db.collection('users').doc(uid);
  try {
    const [batchSnap, messageSnap] = await Promise.all([userRoot.collection('smsBatches').get(), userRoot.collection('smsMessages').get()]);
    const allBatches = batchSnap.docs, allMessages = messageSnap.docs;
    const batchesById = new Map(allBatches.map(d => [d.id, d.data() || {}]));
    const messagesByBatch = new Map(), standalone = [];
    for (const m of allMessages) {
      const data = m.data() || {}, bid = String(data.batchId || '');
      const parent = bid ? batchesById.get(bid) : null;
      if (resolveSmsMonth(data, parent) !== month) continue;
      if (bid) { if (!messagesByBatch.has(bid)) messagesByBatch.set(bid, []); messagesByBatch.get(bid).push(m); }
      else standalone.push(m);
    }
    const batches = allBatches.filter(bDoc => {
      const bData = bDoc.data() || {};
      const rows = allMessages.filter(m => (m.data() || {}).batchId === bDoc.id).map(m => m.data() || {});
      const bMonth = resolveSmsMonth(bData, null) || rows.map(m => resolveSmsMonth(m, bData)).find(Boolean) || '';
      return bMonth === month;
    });
    const handled = new Set();
    let deletedBatches = 0, deletedMessages = 0, skippedGroups = 0, failedChunks = 0;
    const failures = [];
    // Each batch and its messages are deleted atomically after transaction-time revalidation.
    for (const b of batches) {
      const rows = messagesByBatch.get(b.id) || []; handled.add(b.id);
      if (rows.length + 1 > SMS_HISTORY_DELETE_MAX_DOCS) { skippedGroups++; continue; }
      try {
        const result = await smsHistoryDeleteTransaction(uid, month, b.ref, rows.map(m => m.ref), true, true);
        if (result.skipped) skippedGroups++; else { deletedBatches += result.deletedBatches || 0; deletedMessages += result.deletedMessages || 0; }
      } catch (e) { failedChunks++; failures.push({ group: 'batch', error: String(e.message || e).slice(0, 160) }); logger.error('SMS history batch deletion failed', { uid, month, batchId: b.id, error: String(e) }); }
    }
    // Orphan batch groups and message-only records are safely chunked; unknown/retry/active statuses are never deleted.
    for (const [bid, rows] of messagesByBatch) {
      if (handled.has(bid)) continue;
      for (let i = 0; i < rows.length; i += SMS_HISTORY_DELETE_MAX_DOCS) {
        const chunk = rows.slice(i, i + SMS_HISTORY_DELETE_MAX_DOCS);
        try { const result = await smsHistoryDeleteTransaction(uid, month, userRoot.collection('smsBatches').doc(bid), chunk.map(m => m.ref), false, false); if (result.skipped) skippedGroups++; else { deletedBatches += result.deletedBatches || 0; deletedMessages += result.deletedMessages || 0; } }
        catch (e) { failedChunks++; failures.push({ group: 'orphan-messages', error: String(e.message || e).slice(0, 160) }); logger.error('SMS history orphan-message deletion failed', { uid, month, batchId: bid, error: String(e) }); }
      }
    }
    for (let i = 0; i < standalone.length; i += SMS_HISTORY_DELETE_MAX_DOCS) {
      const chunk = standalone.slice(i, i + SMS_HISTORY_DELETE_MAX_DOCS);
      try { const result = await smsHistoryDeleteTransaction(uid, month, null, chunk.map(m => m.ref), false, false); if (result.skipped) skippedGroups++; else { deletedBatches += result.deletedBatches || 0; deletedMessages += result.deletedMessages || 0; } }
      catch (e) { failedChunks++; failures.push({ group: 'standalone-messages', error: String(e.message || e).slice(0, 160) }); logger.error('SMS history standalone deletion failed', { uid, month, error: String(e) }); }
    }
    const summary = { uid, month, deletedBatches, deletedMessages, skippedGroups, failedChunks };
    logger.info('SMS_HISTORY_MONTH_DELETE_AUDIT', summary);
    return sendJson(res, failedChunks || skippedGroups ? 207 : 200, { ...summary, partial: !!(failedChunks || skippedGroups), failures });
  } catch (e) {
    logger.error('SMS history month deletion query failed', { uid, month, error: String(e) });
    return sendJson(res, 500, { error: 'Could not safely inspect SMS history for deletion' });
  }
});
