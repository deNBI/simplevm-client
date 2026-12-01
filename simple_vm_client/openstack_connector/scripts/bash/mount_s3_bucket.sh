#!/bin/bash
declare type=TYPE
declare bucket_name=BUCKET_NAME
declare file_path=FILE_PATH
declare storage_url=STORAGE_URL
declare auth_token=AUTH_TOKEN

sudo -v ; curl https://rclone.org/install.sh | sudo bash
sudo rclone config create remote "$type" storage_url="$storage_url" auth_token="$auth_token"
echo "Finished rclone config."
sudo mkdir -p "$file_path"
echo "Made new directory: $file_path"
sudo rclone copy remote:"$bucket_name" "$file_path"
echo "Finished copying content from $bucket_name to $file_path."
    