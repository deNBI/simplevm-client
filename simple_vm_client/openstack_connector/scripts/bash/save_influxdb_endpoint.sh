#!/bin/bash

INFLUXDB_ENDPOINT_ESCAPED='REPLACE_WITH_ACTUAL_INFLUXDB_ENDPOINT'

CONFIG_DIR="/etc/simplevm"
CONFIG_FILE_PATH="$CONFIG_DIR/metadata_config.env"

if [ -z "${INFLUXDB_ENDPOINT_ESCAPED}" ]; then
    echo "Error: InfluxDB endpoint cannot be empty"
    exit 1
fi

if [ ! -d "$CONFIG_DIR" ]; then
  mkdir -p "$CONFIG_DIR" || { echo "Error creating directory $CONFIG_DIR"; exit 1; }
  chmod 700 "$CONFIG_DIR"
  chown root:root "$CONFIG_DIR"
fi

touch "$CONFIG_FILE_PATH" || { echo "Error creating file $CONFIG_FILE_PATH"; exit 1; }
chmod 600 "$CONFIG_FILE_PATH"
chown root:root "$CONFIG_FILE_PATH"

# Replace existing entry or append a new one
sed -i '/^INFLUXDB_ENDPOINT=/d' "$CONFIG_FILE_PATH"
echo "INFLUXDB_ENDPOINT=$INFLUXDB_ENDPOINT_ESCAPED" >> "$CONFIG_FILE_PATH" || { echo "Error writing to file $CONFIG_FILE_PATH"; exit 1; }

echo "InfluxDB endpoint has been set in $CONFIG_FILE_PATH."
