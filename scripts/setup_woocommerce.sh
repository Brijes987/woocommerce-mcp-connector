#!/usr/bin/env bash
# Installs WooCommerce in the docker/ stack, seeds FAKE data and creates a READ-ONLY API key.
# Run from the repo root after `docker compose -f docker/docker-compose.yml up -d`.
# Needs bash (Git Bash / WSL on Windows). Status: written to the documented WP-CLI/WooCommerce
# interfaces but NOT executed by the author of this file; see "Manual fallback" in README.md.
set -euo pipefail

DC="docker compose -f docker/docker-compose.yml"
WP="$DC run --rm wpcli wp"
URL="http://localhost:8080"

echo "Waiting for WordPress..."
until curl -fsS -o /dev/null "$URL/wp-login.php" 2>/dev/null || curl -sS -o /dev/null -w '%{http_code}' "$URL" | grep -qE '200|302|301'; do sleep 3; done

$WP core is-installed 2>/dev/null || $WP core install --url="$URL" --title="Mock Store" \
  --admin_user=admin --admin_password=admin_local_only --admin_email=admin@example.com --skip-email
$WP plugin install woocommerce --activate
$WP rewrite structure '/%postname%/' --hard        # without pretty permalinks /wp-json is a 404
$WP option update woocommerce_currency INR

echo "Seeding 25 fake products..."
names=("Cotton Kurta" "Linen Shirt" "Denim Jacket" "Silk Scarf" "Leather Wallet" "Canvas Tote" \
 "Running Shoes" "Wool Socks" "Steel Bottle" "Ceramic Mug" "Desk Lamp" "Yoga Mat" "Notebook Set" \
 "Wireless Mouse" "Phone Stand" "Bamboo Brush" "Soy Candle" "Tea Sampler" "Coffee Beans" \
 "Hand Cream" "Beard Oil" "Sunglasses" "Travel Pouch" "Backpack" "Cap")
for i in "${!names[@]}"; do
  qty=$(( (i % 4) * 7 ))
  $WP wc product create --user=admin --name="${names[$i]}" --type=simple \
    --regular_price="$((299 + 50 * i))" --sku="SKU-$(printf '%04d' $((101 + i)))" \
    --manage_stock=true --stock_quantity="$qty" \
    --description="<p>Fake product ${names[$i]}.</p>" --porcelain >/dev/null
done

echo "Seeding 40 fake orders..."
statuses=(processing completed completed pending on-hold cancelled refunded failed completed processing)
first=(Priya Rahul Anita Vikram Sneha Arjun Meera Karan Divya Rohan Neha Amit)
last=(Sharma Verma Iyer Singh Patel Nair Gupta Reddy Das Mehta Kapoor Joshi)
for i in $(seq 0 39); do
  c=$((i % 12)); s=${statuses[$((i % 10))]}
  email=$(echo "${first[$c]}.${last[$c]}@example.com" | tr '[:upper:]' '[:lower:]')
  billing="{\"first_name\":\"${first[$c]}\",\"last_name\":\"${last[$c]}\",\"address_1\":\"$((10 + i)) MG Road\",\"city\":\"Bengaluru\",\"postcode\":\"560001\",\"country\":\"IN\",\"state\":\"KA\",\"email\":\"$email\",\"phone\":\"+91987650$((1000 + c))\"}"
  $WP wc shop_order create --user=admin --status="$s" --billing="$billing" --shipping="$billing" \
    --line_items="[{\"product_id\":$((RANDOM % 5 + 1)),\"quantity\":$((RANDOM % 3 + 1))}]" \
    --porcelain >/dev/null || true
done

echo "Creating a READ-ONLY REST API key..."
# WP-CLI has no command for this, so insert the row WooCommerce itself would create (permissions=read).
OUT=$($WP eval '
global $wpdb;
$ck = "ck_" . wc_rand_hash(); $cs = "cs_" . wc_rand_hash();
$wpdb->insert($wpdb->prefix . "woocommerce_api_keys", [
  "user_id" => 1, "description" => "mcp-connector (read only)", "permissions" => "read",
  "consumer_key" => wc_api_hash($ck), "consumer_secret" => $cs, "truncated_key" => substr($ck, -7),
]);
echo "$ck $cs";')
KEY=$(echo "$OUT" | awk '{print $1}'); SECRET=$(echo "$OUT" | awk '{print $2}')

cat <<MSG

Done. Put these in your .env (do NOT commit it):

WC_BASE_URL=$URL
WC_CONSUMER_KEY=$KEY
WC_CONSUMER_SECRET=$SECRET

Then:  python -m scripts.live_smoke_test
MSG
