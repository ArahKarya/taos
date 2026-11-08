-- #50: biaya perolehan dust, agar dust bisa digabung ke entry berikutnya tanpa mengacaukan PnL.
ALTER TABLE positions ADD COLUMN dust_cost ANY NOT NULL DEFAULT '0' CHECK ((typeof(dust_cost) = 'text' AND dust_cost GLOB '*[0-9]*' AND dust_cost NOT GLOB '*[^0-9.-]*' AND dust_cost NOT GLOB '?*-*' AND dust_cost NOT GLOB '*.*.*'));
