#!/bin/bash
declare bucket_name=USE_BUCKET_NAME
declare file_path=USE_FILE_PATH
declare endpoint_url=USE_ENDPOINT_URL
declare region=USE_BUCKET_REGION
declare access_key=USE_ACCESS_KEY
declare secret_key=USE_SECRET_KEY

declare method=USE_METHOD
declare tool=USE_TOOL


sudo mkdir -p "$file_path"
echo "[mount_s3_bucket] Made target directory: $file_path"
    
echo "[mount_s3_bucket] tool=$tool method=$method bucket_name=$bucket_name file_path=$file_path"

if [ "$method" == "mount" ]; then
    echo "[mount_s3_bucket] Installing fuse3 for mounting..."
    sudo apt-get update && sudo apt-get install -y fuse3 || { echo "Error installing fuse3"; exit 1; }
fi

echo "[mount_s3_bucket] Installing S3 tool $tool..."
if [ "$tool" == "rclone" ]; then
    sudo apt-get update && sudo apt-get install -y rclone || { echo "Error installing rclone"; exit 1; }

    sudo rclone config create remote s3 provider=Other env_auth=false endpoint="$endpoint_url" region="$region" access_key_id="$access_key" secret_access_key="$secret_key"
    echo "[mount_s3_bucket] Finished rclone config."

    echo "[mount_s3_bucket] Accessing S3 using $method..."
    if [ "$method" == "copy" ]; then
        sudo rclone copy remote:"$bucket_name" "$file_path"
        echo "[mount_s3_bucket] Finished copying content from $bucket_name to $file_path."
    elif [ "$method" == "mount" ]; then
        sudo rclone mount remote:"$bucket_name" "$file_path" --daemon --allow-other
        echo "[mount_s3_bucket] Finished mounting bucket $bucket_name to $file_path."
    else
        echo "[mount_s3_bucket] Unsupported method $method for $tool."
        exit 1
    fi
elif [ "$tool" == "geesefs" ]; then
    wget https://github.com/yandex-cloud/geesefs/releases/latest/download/geesefs-linux-amd64
    chmod a+x geesefs-linux-amd64
    sudo cp geesefs-linux-amd64 /usr/bin/geesefs

    echo "[mount_s3_bucket] Accessing S3 using $method..."
    if [ "$method" == "mount" ]; then
        AWS_ACCESS_KEY_ID="$access_key" AWS_SECRET_ACCESS_KEY="$secret_key" AWS_REGION="$region" \
        geesefs --endpoint "$endpoint_url" -o allow_other "$bucket_name" "$file_path"
    else
        echo "[mount_s3_bucket] Unsupported method $method for $tool."
        exit 1
    fi
elif [ "$tool" == "s5cmd" ]; then
    wget https://github.com/peak/s5cmd/releases/download/v2.3.0/s5cmd_2.3.0_linux_amd64.deb
    sudo apt-get update && sudo apt-get install -y ./s5cmd_2.3.0_linux_amd64.deb || { echo "Error installing s5cmd"; exit 1; }
    echo "[mount_s3_bucket] Accessing S3 using $method..."
    if [ "$method" == "copy" ]; then
        AWS_ACCESS_KEY_ID="$access_key" AWS_SECRET_ACCESS_KEY="$secret_key" AWS_REGION="$region" \
        s5cmd --endpoint-url "$endpoint_url" cp "s3://$bucket_name/*" "$file_path/"
    else
        echo "[mount_s3_bucket] Unsupported method $method for $tool."
        exit 1
    fi
else
    echo "[mount_s3_bucket] Unknown S3 tool $tool."
    exit 1
fi

echo "[mount_s3_bucket] done: $bucket_name mounted at $file_path with method: $method"