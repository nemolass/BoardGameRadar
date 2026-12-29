UPDATE public.price_history
SET is_preorder = false
WHERE is_preorder IS NULL;

ALTER TABLE public.price_history
ALTER COLUMN is_preorder SET DEFAULT false;

ALTER TABLE public.price_history
ALTER COLUMN is_preorder SET NOT NULL;
