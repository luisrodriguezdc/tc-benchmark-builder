-- A reference-error flag finishes that segment.
-- The batch is completed when every segment is either flagged source_error
-- or fully annotated (validated or rejected). Existing annotations and flags
-- are not rewritten. claim_batch already refuses a new claim only while a
-- batch is active, so completing this batch unlocks the next one.

CREATE OR REPLACE FUNCTION batch_settlement(p_batch_id uuid)
RETURNS TABLE (resolved integer, total integer)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
  WITH items AS (
    SELECT
      bi.id,
      bi.source_error,
      count(bic.candidate_id) AS n_cand,
      count(a.id) FILTER (WHERE a.status IN ('validated', 'rejected')) AS n_resolved
    FROM batch_items bi
    JOIN batches b ON b.id = bi.batch_id
    LEFT JOIN batch_item_candidates bic ON bic.batch_item_id = bi.id
    LEFT JOIN annotations a
      ON a.candidate_id = bic.candidate_id
     AND a.annotator_id = b.owner_id
    WHERE bi.batch_id = p_batch_id
    GROUP BY bi.id, bi.source_error
  )
  SELECT
    COALESCE(SUM(
      CASE
        WHEN source_error OR (n_cand > 0 AND n_resolved = n_cand) THEN 1
        ELSE 0
      END
    ), 0)::integer AS resolved,
    COUNT(*)::integer AS total
  FROM items;
$$;

REVOKE ALL ON FUNCTION batch_settlement(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION batch_settlement(uuid) FROM anon, authenticated;

CREATE OR REPLACE FUNCTION refresh_batch_completion(p_batch_id uuid)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  v_status batch_status;
  v_resolved integer;
  v_total integer;
  v_complete boolean;
BEGIN
  SELECT status INTO v_status FROM batches WHERE id = p_batch_id;
  IF NOT FOUND OR v_status = 'released' THEN
    RETURN;
  END IF;

  SELECT s.resolved, s.total INTO v_resolved, v_total
  FROM batch_settlement(p_batch_id) AS s;
  v_complete := COALESCE(v_total, 0) > 0 AND COALESCE(v_resolved, 0) = v_total;

  IF v_complete AND v_status = 'active' THEN
    UPDATE batches
    SET status = 'completed', completed_at = now()
    WHERE id = p_batch_id AND status = 'active';
  ELSIF NOT v_complete AND v_status = 'completed' THEN
    UPDATE batches
    SET status = 'active', completed_at = NULL
    WHERE id = p_batch_id AND status = 'completed';
  END IF;
END;
$$;

REVOKE ALL ON FUNCTION refresh_batch_completion(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION refresh_batch_completion(uuid) FROM anon, authenticated;

CREATE OR REPLACE FUNCTION batch_segment_counts(p_batch_id uuid)
RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  v_resolved integer;
  v_total integer;
BEGIN
  IF auth.uid() IS NULL OR NOT is_active_user() THEN
    RAISE EXCEPTION 'Not authenticated';
  END IF;
  SELECT s.resolved, s.total INTO v_resolved, v_total
  FROM batch_settlement(p_batch_id) AS s;
  RETURN jsonb_build_object(
    'resolved', COALESCE(v_resolved, 0),
    'total', COALESCE(v_total, 0)
  );
END;
$$;

REVOKE ALL ON FUNCTION batch_segment_counts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION batch_segment_counts(uuid) TO authenticated;

CREATE OR REPLACE FUNCTION save_annotation(
  p_candidate_id uuid,
  p_batch_id uuid,
  p_status text,
  p_edited_text text,
  p_error_type text,
  p_severity text,
  p_rejection_reason text,
  p_comment text,
  p_expected_version integer
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  v_uid uuid := auth.uid();
  v_row annotations%ROWTYPE;
  v_reason rejection_reason;
BEGIN
  IF v_uid IS NULL THEN
    RAISE EXCEPTION 'Not authenticated';
  END IF;
  IF NOT is_active_user() THEN
    RAISE EXCEPTION 'Account is not active';
  END IF;
  IF p_status NOT IN ('draft', 'validated', 'rejected') THEN
    RAISE EXCEPTION 'Invalid status';
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM batch_item_candidates bic
    JOIN batch_items bi ON bi.id = bic.batch_item_id
    JOIN batches b ON b.id = bi.batch_id
    WHERE bic.candidate_id = p_candidate_id
      AND bi.batch_id = p_batch_id
      AND b.owner_id = v_uid
  ) THEN
    RAISE EXCEPTION 'Candidate is not in your batch';
  END IF;

  IF p_status = 'rejected' THEN
    IF p_rejection_reason IS NULL OR p_rejection_reason = '' THEN
      RAISE EXCEPTION 'Rejection reason is required';
    END IF;
    v_reason := p_rejection_reason::rejection_reason;
  ELSE
    v_reason := NULL;
  END IF;

  SELECT * INTO v_row
  FROM annotations
  WHERE candidate_id = p_candidate_id AND annotator_id = v_uid;

  IF NOT FOUND THEN
    IF coalesce(p_expected_version, 0) <> 0 THEN
      RAISE EXCEPTION 'version_conflict' USING ERRCODE = '40001';
    END IF;
    INSERT INTO annotations (
      candidate_id, annotator_id, batch_id, status, edited_text,
      error_type, severity, rejection_reason, comment, version
    ) VALUES (
      p_candidate_id, v_uid, p_batch_id, p_status::annotation_status, p_edited_text,
      p_error_type::error_type, p_severity::severity, v_reason, p_comment, 1
    ) RETURNING * INTO v_row;
  ELSE
    IF v_row.version IS DISTINCT FROM p_expected_version THEN
      RAISE EXCEPTION 'version_conflict' USING ERRCODE = '40001';
    END IF;
    UPDATE annotations SET
      status = p_status::annotation_status,
      edited_text = p_edited_text,
      error_type = p_error_type::error_type,
      severity = p_severity::severity,
      rejection_reason = v_reason,
      comment = p_comment,
      version = annotations.version + 1,
      batch_id = p_batch_id
    WHERE id = v_row.id AND version = p_expected_version
    RETURNING * INTO v_row;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'version_conflict' USING ERRCODE = '40001';
    END IF;
  END IF;

  INSERT INTO annotation_history (annotation_id, rev, snapshot)
  VALUES (v_row.id, v_row.version, to_jsonb(v_row));

  PERFORM refresh_batch_completion(p_batch_id);

  RETURN to_jsonb(v_row);
END;
$$;

GRANT EXECUTE ON FUNCTION save_annotation(uuid, uuid, text, text, text, text, text, text, integer) TO authenticated;

CREATE OR REPLACE FUNCTION flag_source_error(
  p_batch_id uuid,
  p_segment_id uuid,
  p_flagged boolean
) RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
  IF auth.uid() IS NULL OR NOT is_active_user() THEN
    RAISE EXCEPTION 'Not authenticated';
  END IF;
  UPDATE batch_items bi
  SET source_error = coalesce(p_flagged, false)
  FROM batches b
  WHERE bi.batch_id = b.id
    AND bi.batch_id = p_batch_id
    AND bi.segment_id = p_segment_id
    AND (b.owner_id = auth.uid() OR is_admin());
  IF NOT FOUND THEN
    RAISE EXCEPTION 'Segment is not in your batch';
  END IF;
  PERFORM refresh_batch_completion(p_batch_id);
END;
$$;

GRANT EXECUTE ON FUNCTION flag_source_error(uuid, uuid, boolean) TO authenticated;

-- Release batches that are already settled but still stored as active.
-- This updates batch status only. It does not change annotation rows.
DO $$
DECLARE
  r uuid;
BEGIN
  FOR r IN SELECT id FROM batches WHERE status = 'active'
  LOOP
    PERFORM refresh_batch_completion(r);
  END LOOP;
END $$;
