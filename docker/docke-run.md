docker pull debian:bookworm

docker build --pull=false -t bookworm:ohmo .

docker run -itd \
  --name openhanress \
  --network host \
  -v /Users/baimao/project/curr_project:/root/project \
  -v /Users/baimao/Library/docker/debian_data/.agents:/root/.agents \
  -v /Users/baimao/Library/docker/debian_data/.claude:/root/.claude \
  -v /Users/baimao/Library/docker/debian_data/.ohmo:/root/.ohmo \
  -v /Users/baimao/Library/docker/debian_data/.openharness:/root/.openharness \
  debian:bookworm-ohmo