-- FICTIONAL demo data. Spreads the sample tables over several schemas, like a replicated platform,
-- and adds tasks whose JSON items differ from one organization to another.
BEGIN;
CREATE SCHEMA platform; CREATE SCHEMA crm; CREATE SCHEMA billing; CREATE SCHEMA tracking; CREATE SCHEMA tasks;
ALTER TABLE public.organizations SET SCHEMA platform;
ALTER TABLE public.users SET SCHEMA platform;
ALTER TABLE public.dashboards SET SCHEMA platform;
ALTER TABLE public.customers SET SCHEMA crm;
ALTER TABLE public.support_tickets SET SCHEMA crm;
ALTER TABLE public.subscriptions SET SCHEMA billing;
ALTER TABLE public.invoices SET SCHEMA billing;
ALTER TABLE public.usage_events SET SCHEMA tracking;

CREATE TABLE tasks.task_types (
  id SERIAL PRIMARY KEY,
  organization_id INTEGER NOT NULL REFERENCES platform.organizations(id),
  name TEXT NOT NULL,
  items JSONB NOT NULL
);
COMMENT ON COLUMN tasks.task_types.items IS 'definition of the fields to fill in for this type of task';
CREATE TABLE tasks.tasks (
  id SERIAL PRIMARY KEY,
  organization_id INTEGER NOT NULL REFERENCES platform.organizations(id),
  task_type_id INTEGER NOT NULL REFERENCES tasks.task_types(id),
  customer_id INTEGER REFERENCES crm.customers(id),
  status TEXT NOT NULL CHECK (status IN ('todo', 'in_progress', 'done')),
  created_at TIMESTAMP NOT NULL,
  completed_at TIMESTAMP,
  items JSONB NOT NULL
);
COMMENT ON COLUMN tasks.tasks.items IS 'values filled in for this task, one entry per item of the task type';
CREATE TABLE tasks.task_comments (
  id SERIAL PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tasks.tasks(id),
  body TEXT NOT NULL,
  created_at TIMESTAMP NOT NULL
);
COMMENT ON COLUMN billing.subscriptions.status IS 'trl trial, act active, pau paused, cxl cancelled';
COMMENT ON COLUMN billing.subscriptions.mrr_cents IS 'monthly recurring revenue in cents';
COMMENT ON COLUMN billing.subscriptions.plan_code IS 'bas basic, pro professional, ent enterprise, trl trial';
COMMENT ON COLUMN billing.invoices.status IS 'due due, pd paid, vd void, pdue past due';
COMMENT ON COLUMN billing.invoices.amount_cents IS 'amount in cents';
COMMENT ON COLUMN crm.support_tickets.status IS 'opn open, pnd pending, rsv resolved, cls closed';
COMMENT ON COLUMN crm.support_tickets.priority IS 'low, med medium, high, urg urgent';

INSERT INTO tasks.task_types (organization_id, name, items)
SELECT id, 'Inspection', '[{"key":"temperature","label":"Temperature","type":"number","unit":"C"},{"key":"pressure","label":"Pressure","type":"number","unit":"bar"},{"key":"compliant","label":"Compliant","type":"boolean"}]'::jsonb
FROM platform.organizations WHERE id % 2 = 1;
INSERT INTO tasks.task_types (organization_id, name, items)
SELECT id, 'Delivery', '[{"key":"packages","label":"Packages","type":"number"},{"key":"delay_minutes","label":"Delay","type":"number","unit":"min"},{"key":"zone","label":"Zone","type":"text"}]'::jsonb
FROM platform.organizations WHERE id % 2 = 0;

INSERT INTO tasks.tasks (organization_id, task_type_id, customer_id, status, created_at, completed_at, items)
SELECT t.organization_id, t.id,
       (SELECT c.id FROM crm.customers c WHERE c.organization_id = t.organization_id ORDER BY (c.id * 7 + n) % 31, c.id LIMIT 1),
       (ARRAY['done', 'done', 'in_progress', 'todo'])[1 + n % 4],
       TIMESTAMP '2026-01-04 08:00' + n * INTERVAL '29 hours',
       CASE WHEN n % 4 < 2 THEN TIMESTAMP '2026-01-04 08:00' + n * INTERVAL '29 hours' + (3 + n % 40) * INTERVAL '1 hour' END,
       CASE t.name
         WHEN 'Inspection' THEN jsonb_build_array(
           jsonb_build_object('key', 'temperature', 'label', 'Temperature', 'value', 18 + (n * 7) % 15),
           jsonb_build_object('key', 'pressure', 'label', 'Pressure', 'value', round((1 + (n * 13) % 30 / 10.0)::numeric, 1)),
           jsonb_build_object('key', 'compliant', 'label', 'Compliant', 'value', n % 6 <> 0))
         ELSE jsonb_build_array(
           jsonb_build_object('key', 'packages', 'label', 'Packages', 'value', 1 + (n * 5) % 12),
           jsonb_build_object('key', 'delay_minutes', 'label', 'Delay', 'value', (n * 11) % 45),
           jsonb_build_object('key', 'zone', 'label', 'Zone', 'value', (ARRAY['North', 'South', 'East', 'West'])[1 + n % 4]))
       END
FROM tasks.task_types t, generate_series(1, 160) n;
INSERT INTO tasks.task_comments (task_id, body, created_at)
SELECT id, 'Comment on task ' || id, created_at + INTERVAL '1 hour' FROM tasks.tasks WHERE id % 3 = 0;
COMMIT;
ANALYZE;
