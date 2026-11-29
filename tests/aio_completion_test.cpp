#include "linux_aligned_file_reader.h"
#include <filesystem>
#include <fstream>
#include <iostream>
int main() {
  const std::string path="/tmp/iv-a-aio-"+std::to_string(getpid());
  {std::ofstream file(path,std::ios::binary);std::vector<char> bytes(4096,42);file.write(bytes.data(),bytes.size());}
  LinuxAlignedFileReader reader;reader.open(path);reader.register_thread();auto &ctx=reader.get_ctx();
  void *buffer=nullptr;if(posix_memalign(&buffer,4096,8192))return 2;
  for(bool asynchronous:{false,true}) {
    std::vector<AlignedRead> reqs{{0,8192,buffer}};bool caught=false;
    try{if(asynchronous){auto n=reader.submit_reqs(reqs,ctx);reader.get_events(ctx,n);}else reader.read(reqs,ctx);}
    catch(const std::runtime_error&){caught=true;}
    if(!caught)throw std::runtime_error("short read was accepted");
    reqs[0].len=4096;auto n=reader.submit_reqs(reqs,ctx);reader.get_events(ctx,n);
    if(static_cast<char*>(buffer)[4095]!=42)throw std::runtime_error("valid read mismatch after failure");
  }
  free(buffer);reader.deregister_thread();reader.close();std::filesystem::remove(path);
  std::cout<<"PASS AIO completion: short read rejected, completed batch drained, next read valid\n";
}
