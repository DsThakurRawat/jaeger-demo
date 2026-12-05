#!/bin/bash

# Copyright (c) 2026 The Jaeger Authors.
# SPDX-License-Identifier: Apache-2.0

SHUNIT2="${SHUNIT2:?'expecting SHUNIT2 env var pointing to a dir with https://github.com/kward/shunit2 clone'}"

DIR="$(cd "$(dirname "$0")" && pwd)"
VALUES="$DIR/jaeger-values.yaml"
CONFIG="$DIR/jaeger-config.yaml"

# value_in_block KEY_PATH FILE prints the value of a scalar nested under
# top-level key "$1" at the given indentation, e.g. value_in_block esIndexCleaner "  numberOfDays".
value_in_block() {
  local block=$1 key=$2 file=$3
  awk -v block="$block" -v key="$key" '
    $0 ~ "^"block":" { in_block = 1; next }
    in_block && /^[^ #]/ { in_block = 0 }
    in_block && index($0, key":") == 1 {
      sub(key":[ ]*", ""); gsub(/"/, ""); print; exit
    }
  ' "$file"
}

testIndexCleanerIsEnabled() {
  assertEquals "true" "$(value_in_block esIndexCleaner "  enabled" "$VALUES")"
}

testRetentionIs7Days() {
  assertEquals "7" "$(value_in_block esIndexCleaner "  numberOfDays" "$VALUES")"
}

testCleanerImageTagIsPinnedToPublishedRelease() {
  tag=$(awk '/^esIndexCleaner:/{b=1;next} b&&/^[^ #]/{b=0} b&&/^    tag:/{gsub(/"/,"",$2);print $2}' "$VALUES")
  local version=${tag%%@*}
  local digest=${tag#*@}
  assertTrue "tag '$tag' should contain a release version" "[[ '$version' =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]"
  assertTrue "tag '$tag' should contain a sha256 digest" "[[ '$digest' =~ ^sha256:[a-f0-9]{64}$ ]]"
}

# Pinned es-index-cleaner 2.23.0 appends "-" to a nonempty prefix without one and
# matches "<prefix>jaeger-(span|service|...)-<date>", so the value here must
# equal the index_prefix Jaeger writes with.
testCleanerPrefixMatchesJaegerIndexPrefix() {
  written=$(awk '/index_prefix:/{gsub(/"/,"",$2);print $2;exit}' "$CONFIG")
  cleaned=$(value_in_block esIndexCleaner "    index-prefix" "$VALUES")
  assertNotNull "index_prefix should be set in jaeger-config.yaml" "$written"
  assertEquals "jaeger-main" "$written"
  assertEquals "$written" "$cleaned"
}

# The Jaeger indices use the daily date layout the cleaner expects by default.
testJaegerWritesDailyIndicesWithDefaultDateLayout() {
  assertEquals "$(grep -c 'date_layout:' "$CONFIG")" "$(grep -c 'date_layout: "2006-01-02"' "$CONFIG")"
  assertEquals "$(grep -c 'rollover_frequency:' "$CONFIG")" "$(grep -c 'rollover_frequency: "day"' "$CONFIG")"
}

# Both deploy paths set every HotROD image field, so a pin here would only go stale
# (it sat at 1.72.0 after the real pin moved to 2.23.0, #193).
# shellcheck disable=SC2016 # the expected strings are literal source text
testHotrodImageIsLeftToTheDeployPaths() {
  image=$(awk '/^hotrod:/{b=1;next} b&&/^[^ #]/{b=0} b&&/^  image:/{print; exit}' "$VALUES")
  assertNull "hotrod.image should not be set in jaeger-values.yaml" "$image"
  assertContains "$(cat "$DIR/deploy-all.sh")" '--set hotrod.image.tag="${HOTROD_IMAGE_TAG}"'
  assertContains "$(cat "$DIR/../../helmfile/jaeger-images.yaml.gotmpl")" '$images.hotrod.tag'
}

# Jaeger and its cleaner present the credentials of the Secret that
# scripts/demo/opensearch_security.py creates. Neither file holds a password:
# the chart reads it into ES_PASSWORD and the configuration expands that.
# shellcheck disable=SC2016 # the expected string is literal source text
testStorageCredentialsComeFromTheBootstrappedSecret() {
  assertEquals "false" "$(value_in_block storage "    anonymous" "$VALUES")"
  assertEquals "jaeger" "$(value_in_block storage "    user" "$VALUES")"
  assertEquals "true" "$(value_in_block storage "    usePassword" "$VALUES")"
  assertEquals "jaeger-opensearch-credentials" "$(value_in_block storage "    existingSecret" "$VALUES")"
  assertEquals "password" "$(value_in_block storage "    existingSecretKey" "$VALUES")"
  assertEquals "1" "$(grep -c '^              username: jaeger$' "$CONFIG")"
  assertEquals "1" "$(grep -c '^              password: ${env:ES_PASSWORD}$' "$CONFIG")"
  # The archive backend reuses the primary backend's credentials.
  assertEquals "1" "$(grep -c '^          auth: &opensearch_auth$' "$CONFIG")"
  assertEquals "1" "$(grep -c '^          auth: \*opensearch_auth$' "$CONFIG")"
  assertNull "a literal password" "$(grep -hE '^[^#]*[Pp]assword: ' "$CONFIG" "$VALUES" | grep -vE 'password: \$\{env:ES_PASSWORD\}$|usePassword: true$')"
  # Neither deploy path overrides the values file with the unauthenticated settings.
  assertNotContains "$(cat "$DIR/deploy-all.sh" "$DIR/../../helmfile.yaml")" 'elasticsearch.anonymous'
  assertNotContains "$(cat "$DIR/deploy-all.sh" "$DIR/../../helmfile.yaml")" 'usePassword'
}

testQueryReadsUIConfigFromChartMount() {
  assertEquals "/etc/jaeger/ui-config/ui-config.json" "$(value_in_block extensions "      config_file" "$CONFIG")"
}

# shellcheck disable=SC1091
source "$SHUNIT2/shunit2"
