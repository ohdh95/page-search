#pragma once
#include <cstdint>
#include <stdexcept>
#include <vector>

// Packed partition file pages: one ID array and64-bit page boundaries. No
// per-page heap allocation and no second node->slot mapping. Header offsets
// are handled by the graph reader, never included in these page IDs.
class FlatPageLayout {
  std::vector<unsigned> ids_;
  std::vector<uint64_t> offsets_;
  size_t next_ = 0;
 public:
  struct ConstPage {
    const FlatPageLayout *owner; size_t page;
    size_t size() const { return owner->offsets_[page+1]-owner->offsets_[page]; }
    const unsigned *data() const { return owner->ids_.data()+owner->offsets_[page]; }
    const unsigned *begin() const { return data(); }
    const unsigned *end() const { return data()+size(); }
    unsigned operator[](size_t slot) const { return data()[slot]; }
  };
  struct Page {
    FlatPageLayout *owner; size_t page;
    void resize(size_t count) {
      if (page!=owner->next_) throw std::logic_error("partition pages must be loaded in slot order");
      owner->ids_.resize(owner->ids_.size()+count);
      owner->offsets_[page+1]=owner->ids_.size(); ++owner->next_;
    }
    size_t size() const { return owner->offsets_[page+1]-owner->offsets_[page]; }
    unsigned *data() const { return owner->ids_.data()+owner->offsets_[page]; }
    unsigned *begin() const { return data(); }
    unsigned *end() const { return data()+size(); }
    unsigned &operator[](size_t slot) const { return data()[slot]; }
  };
  void resize(size_t pages) { ids_.clear(); offsets_.assign(pages+1,0); next_=0; }
  void reserve_nodes(size_t nodes) { ids_.reserve(nodes); }
  size_t size() const { return offsets_.empty()?0:offsets_.size()-1; }
  Page operator[](size_t page) { return {this,page}; }
  ConstPage operator[](size_t page) const { return {this,page}; }
  Page at(size_t page) { if(page>=size())throw std::out_of_range("partition page");return {this,page}; }
  ConstPage at(size_t page) const { if(page>=size())throw std::out_of_range("partition page");return {this,page}; }
  uint64_t allocated_bytes() const { return ids_.capacity()*sizeof(unsigned)+offsets_.capacity()*sizeof(uint64_t); }
};
